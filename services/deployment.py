"""Running a deployment.

A repository with deploy settings runs through services.executors (Ansible, Terraform
or Argo CD, on the repository's code at the approved commit). Otherwise this is the
original manual flow: submit the named playbook to Receptor, poll for completion, and
record the outcome with audit records and notifications. Currently invoked as a FastAPI background task; nothing in
here depends on the web application, so a worker process could import and call it
unchanged.
"""

import asyncio
import json
import logging
from datetime import datetime

from audit_log import AuditAction, AuditLogger
from core.db import SessionLocal
from core.models import Change, Deployment
from core.settings import settings
from services import deployment_records, executors, queue
from services.approvals import change_commit, is_approved_for, subject_hash
from services.deploy_orders import order_is_authentic
from services.notifications import get_manager
from plugins import registry as plugin_registry

logger = logging.getLogger(__name__)


async def _record_outcome(db, audit_logger, deployment, change, change_dict, outcome) -> None:
    """Record a configured executor's result: status, logs, audit and notification."""
    deployment.status = outcome.state
    deployment.completed_at = datetime.utcnow()
    deployment.log_data = outcome.logs
    deployment.error_message = outcome.error
    if outcome.summary:
        deployment.result_summary = json.dumps(outcome.summary)
    if change:
        change.deployment_status = outcome.state
    db.commit()

    details = {"deployment_id": deployment.deployment_id, "environment": deployment.environment,
               "executor": deployment.executor, "commit_sha": deployment.commit_sha}
    if outcome.state == "succeeded":
        logger.info(f"Deployment {deployment.deployment_id} succeeded")
        audit_logger.log_success(
            actor=deployment.triggered_by,
            action=AuditAction.DEPLOYMENT_SUCCESS,
            actor_role="editor",
            resource_type="change",
            resource_id=deployment.change_id,
            details=details,
        )
        kind, message = "deployment_success", "succeeded"
    else:
        logger.error(f"Deployment {deployment.deployment_id} {outcome.state}: {outcome.error}")
        audit_logger.log_failure(
            actor=deployment.triggered_by,
            action=AuditAction.DEPLOYMENT_FAILED,
            error=outcome.error or outcome.state,
            resource_type="change",
            resource_id=deployment.change_id,
            details=details,
        )
        kind, message = "deployment_failed", f"{outcome.state}: {outcome.error}"

    notification_manager = get_manager()
    if notification_manager:
        try:
            await notification_manager.send_notification(
                notification_type=kind,
                change=change_dict,
                message=(f"{deployment.executor} deployment {deployment.deployment_id} of change "
                         f"{deployment.change_id} in {deployment.environment} {message}"),
            )
        except Exception as e:
            logger.error(f"Failed to send notification: {e}")


async def deployment_refusal(db, deployment, change) -> str:
    """Why this queued deployment must not run, or "" if it may.

    Rollbacks (dep-rb-*) skip the approval re-check: undoing a deployment must stay
    possible whatever the change or branch has done since. Their order must still
    be authentic, and they still run only inside their deployment window.
    """
    if not order_is_authentic(deployment):
        return ("its deployment order is unsigned or the signature does not match -- it was not "
                "queued by Diffplane, or was altered after it was")
    if deployment.deployment_id.startswith("dep-rb-"):
        # A rollback needs no approval of the change's current commit, but it still
        # runs only inside its deployment window.
        return await window_refusal(deployment, change) if change is not None else ""
    if change is None:
        return f"change {deployment.change_id} no longer exists"
    commit = change_commit(change)
    if commit is not None and deployment.commit_sha != commit:
        return (f"approved for commit {(deployment.commit_sha or 'none')[:12]}, "
                f"but the change is now at {commit[:12]} ({change.status})")
    if deployment.subject_hash and deployment.subject_hash != subject_hash(change):
        return "the change was modified after this deployment was ordered"
    if not await is_approved_for(db, change, deployment.environment):
        return f"change {change.id} is not approved for {deployment.environment} ({change.status})"
    return await window_refusal(deployment, change)


async def window_refusal(deployment, change) -> str:
    """The deployment window, checked again when the deployment is about to run.

    It was checked when the deployment was requested; a deployment that waited in
    the queue (or was reclaimed from a dead worker) must still not start outside
    its window. Fails closed like the request-time check, unless OPA_FAIL_OPEN.
    """
    from core import policy as core_policy

    opa_client = core_policy.get_opa_client()
    if not opa_client:
        return ""
    try:
        window = await opa_client.check_deployment_window({
            "environment": deployment.environment,
            "datacenter": deployment.datacenter,
            "executor": deployment.executor or "ansible",
            "repository": change.repository,
            "change_id": change.id,
            "timestamp": datetime.utcnow().isoformat() + "Z",
            "is_emergency": False,
        })
    except Exception as e:
        if settings.opa_fail_open:
            logger.warning("Deployment window of %s not evaluated (%s); OPA_FAIL_OPEN allows it",
                           deployment.deployment_id, e)
            return ""
        return f"the deployment window could not be evaluated ({e})"
    if window.get("allow") is not True:
        reasons = window.get("deny") or ["blocked by the deployment window policy"]
        return "outside its deployment window: " + "; ".join(reasons if isinstance(reasons, list) else [str(reasons)])
    return ""


async def execute_deployment(deployment_id: str):
    """Execute an Ansible deployment via Receptor"""
    db = SessionLocal()
    audit_logger = AuditLogger(db)
    
    # Pre-declare variables for exception block
    deployment = None
    change_dict = {"change_id": "unknown"}
    
    try:
        deployment = db.query(Deployment).filter(Deployment.deployment_id == deployment_id).first()
        if not deployment:
            logger.error(f"Deployment {deployment_id} not found")
            return
        
        # Prepare change info for notifications
        change = db.query(Change).filter(Change.id == deployment.change_id).first()
        change_title = "Unknown Change"
        risk_level = "medium"
        if change:
            try:
                payload_dict = json.loads(change.payload) if isinstance(change.payload, str) else change.payload
                change_title = payload_dict.get("title", change_title)
                risk_level = payload_dict.get("risk_level", risk_level)
            except:
                pass
        
        change_dict = {
            "change_id": deployment.change_id,
            "title": change_title,
            "environment": deployment.environment,
            "risk_level": risk_level,
            "author": deployment.triggered_by,
            "url": f"http://localhost:8080/#/changes/{deployment.change_id}"
        }
        
        # Send start notification
        notification_manager = get_manager()
        if notification_manager:
            try:
                await notification_manager.send_notification(
                    notification_type="deployment_started",
                    change=change_dict,
                    message=f"{deployment.executor} deployment {deployment_id} started for change {deployment.change_id} in {deployment.environment}"
                )
            except Exception as e:
                logger.error(f"Failed to send notification: {e}")
        
        # The row is only a request. Before anything runs, check that it is an
        # order the API signed (so it was not written straight into the database)
        # and -- except for rollbacks -- that the change is still approved, for
        # this environment, on the same commit and the same reviewed content.
        refusal = await deployment_refusal(db, deployment, change)
        if refusal:
            raise RuntimeError(f"Refusing to deploy: {refusal}")

        # Update status to running
        deployment.status = "running"
        deployment.started_at = datetime.utcnow()
        db.commit()
        
        # Update change status
        if change:
            change.deployment_status = "running"
            db.commit()
        
        if deployment.executor_config:
            try:
                outcome = await executors.run(deployment, db)
            except executors.LeaseLost:
                logger.warning(
                    "Lost the lease on deployment %s; another worker has taken it. Standing down.",
                    deployment_id,
                )
                return
            await _record_outcome(db, audit_logger, deployment, change, change_dict, outcome)
            return

        # Build playbook path. Validated again here: rows queued before payload.deploy
        # was enforced could carry an absolute path or '..'.
        from services.deploy_config import _relative_path
        try:
            _relative_path(deployment.playbook_name or "")
            _relative_path(deployment.inventory or "")
        except ValueError as e:
            raise RuntimeError(f"Refusing to deploy: playbook/inventory {e}")
        playbook_path = f"{settings.ansible_playbook_dir}/{deployment.playbook_name}"
        inventory_path = f"{settings.ansible_inventory_dir}/{deployment.inventory}"
        
        # Parse extra vars
        extra_vars = deployment.extra_vars
        if isinstance(extra_vars, str):
            try:
                extra_vars = json.loads(extra_vars)
            except Exception as e:
                logger.error(f"Failed to parse extra_vars as JSON string: {e}")
                extra_vars = {}
        elif not extra_vars:
            extra_vars = {}
        
        # Get ansible_receptor plugin
        receptor_plugin = plugin_registry.get_plugin("ansible_receptor")
        if not receptor_plugin:
            raise Exception("Ansible Receptor plugin not available")
        
        receptor_client = receptor_plugin.get_receptor_client()
        
        # Get target node info if specified (from plugin's database model)
        from plugins.ansible_receptor.plugin import ReceptorNode
        target_node_address = None
        target_node_id = None
        if deployment.target_node_id:
            target_node = db.query(ReceptorNode).filter(ReceptorNode.node_id == deployment.target_node_id).first()
            if target_node:
                target_node_address = target_node.address
                target_node_id = target_node.node_id
                logger.info(f"Deployment {deployment_id} will target node {target_node_id} in datacenter {target_node.datacenter}")
            else:
                logger.warning(f"Target node {deployment.target_node_id} not found, using default")
        
        # Resume rather than restart. receptor_job_id is recorded before polling
        # begins, so a deployment reclaimed from a dead worker attaches to the job
        # already running on the mesh instead of submitting the same playbook twice.
        if deployment.receptor_job_id:
            job_id = deployment.receptor_job_id
            logger.info(
                "Deployment %s already has Receptor job %s; resuming polling rather than resubmitting",
                deployment_id, job_id,
            )
        else:
            logger.info(f"Submitting deployment {deployment_id} to Receptor")
            job_id = await receptor_client.submit_playbook(
                playbook_path,
                inventory_path,
                extra_vars=extra_vars
            )
            deployment.receptor_job_id = job_id
            db.commit()
        
        # Poll for completion
        # Configurable: the hardcoded 5-minute ceiling marked long but healthy
        # deployments as timed out. DEPLOYMENT_TIMEOUT_SECONDS covers the whole
        # run; DEPLOYMENT_POLL_INTERVAL_SECONDS controls how often we ask.
        max_polls = max(1, int(settings.deployment_timeout_seconds / settings.deployment_poll_interval_seconds))
        for i in range(max_polls):
            await asyncio.sleep(settings.deployment_poll_interval_seconds)

            # Refresh the lease. A False result means another worker reclaimed this
            # deployment -- stop rather than race the new owner for the same row.
            if not await asyncio.to_thread(queue.heartbeat, deployment_id):
                logger.warning(
                    "Lost the lease on deployment %s; another worker has taken it. Standing down.",
                    deployment_id,
                )
                return

            status = await receptor_client.get_job_status(job_id)
            
            if status.get("State") == "Succeeded":
                deployment.status = "succeeded"
                deployment.completed_at = datetime.utcnow()
                
                # Get results
                logs = await receptor_client.get_job_results(job_id)
                deployment.log_data = logs
                deployment.result_summary = json.dumps({"state": "succeeded"})
                
                if change:
                    change.deployment_status = "succeeded"
                
                db.commit()
                logger.info(f"Deployment {deployment_id} succeeded")
                
                # Audit logging
                audit_logger.log_success(
                    actor=deployment.triggered_by,
                    action=AuditAction.DEPLOYMENT_SUCCESS,
                    actor_role="editor", # fallback role
                    resource_type="change",
                    resource_id=deployment.change_id,
                    details={"deployment_id": deployment_id, "environment": deployment.environment}
                )
                
                # Send success notification
                notification_manager = get_manager()
                if notification_manager:
                    try:
                        await notification_manager.send_notification(
                            notification_type="deployment_success",
                            change=change_dict,
                            message=f"Ansible deployment {deployment_id} succeeded for change {deployment.change_id} in {deployment.environment}"
                        )
                    except Exception as e:
                        logger.error(f"Failed to send success notification: {e}")
                break
                
            elif status.get("State") == "Failed":
                deployment.status = "failed"
                deployment.completed_at = datetime.utcnow()
                deployment.error_message = status.get("Error", "Unknown error")
                
                # Get results/logs even on failure
                logs = await receptor_client.get_job_results(job_id)
                deployment.log_data = logs
                
                if change:
                    change.deployment_status = "failed"
                
                db.commit()
                logger.error(f"Deployment {deployment_id} failed: {deployment.error_message}")
                
                # Audit logging
                audit_logger.log_failure(
                    actor=deployment.triggered_by,
                    action=AuditAction.DEPLOYMENT_FAILED,
                    error=deployment.error_message,
                    resource_type="change",
                    resource_id=deployment.change_id,
                    details={"deployment_id": deployment_id, "environment": deployment.environment}
                )
                
                # Send failure notification
                notification_manager = get_manager()
                if notification_manager:
                    try:
                        await notification_manager.send_notification(
                            notification_type="deployment_failed",
                            change=change_dict,
                            message=f"Ansible deployment {deployment_id} failed for change {deployment.change_id} in {deployment.environment}. Error: {deployment.error_message}"
                        )
                    except Exception as e:
                        logger.error(f"Failed to send failure notification: {e}")
                break
        
        else:
            # Timeout
            deployment.status = "timeout"
            deployment.completed_at = datetime.utcnow()
            deployment.error_message = f"Deployment timed out after {settings.deployment_timeout_seconds}s"
            
            if change:
                change.deployment_status = "timeout"
            
            db.commit()
            logger.warning(f"Deployment {deployment_id} timed out")
            
            # Audit logging
            audit_logger.log_failure(
                actor=deployment.triggered_by,
                action=AuditAction.DEPLOYMENT_FAILED,
                error=f"Deployment timed out after {settings.deployment_timeout_seconds}s",
                resource_type="change",
                resource_id=deployment.change_id,
                details={"deployment_id": deployment_id, "environment": deployment.environment}
            )
            
            notification_manager = get_manager()
            if notification_manager:
                try:
                    await notification_manager.send_notification(
                        notification_type="deployment_failed",
                        change=change_dict,
                        message=f"Ansible deployment {deployment_id} timed out for change {deployment.change_id} in {deployment.environment}"
                    )
                except Exception as e:
                    logger.error(f"Failed to send timeout notification: {e}")
            
    except Exception as e:
        logger.error(f"Error executing deployment {deployment_id}: {str(e)}")
        if deployment:
            deployment.status = "failed"
            deployment.completed_at = datetime.utcnow()
            deployment.error_message = str(e)
            
            if change:
                change.deployment_status = "failed"
            
            db.commit()
            
            # Audit logging
            try:
                audit_logger.log_failure(
                    actor=deployment.triggered_by,
                    action=AuditAction.DEPLOYMENT_FAILED,
                    error=str(e),
                    resource_type="change",
                    resource_id=deployment.change_id,
                    details={"deployment_id": deployment_id}
                )
            except:
                pass
        
        notification_manager = get_manager()
        if notification_manager:
            try:
                await notification_manager.send_notification(
                    notification_type="deployment_failed",
                    change=change_dict,
                    message=f"Ansible deployment {deployment_id} failed with system execution error: {str(e)}"
                )
            except Exception as ne:
                logger.error(f"Failed to send execution error notification: {ne}")
    finally:
        # Every way a deployment ends -- success, failure, timeout, refusal, an
        # error -- passes here: seal its ledger record. Not when this worker lost the
        # lease (still running: the new owner seals it), and never fail the
        # deployment over it: the sweep (deployment_records.seal_missing) retries.
        if deployment is not None and deployment.status in deployment_records.TERMINAL:
            try:
                await deployment_records.seal(db, deployment)
            except Exception as e:
                db.rollback()
                logger.error("Could not seal the ledger record of %s: %s", deployment_id, e)
        db.close()
