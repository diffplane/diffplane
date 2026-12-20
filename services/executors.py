"""Executors for repositories with deploy settings (services.deploy_config).

Each runs one deployment and returns an Outcome. Ansible and Terraform run the
repository's code at the deployment's commit: the archive is fetched from the VCS
here and shipped with the job, so executors need no VCS credentials and cannot run
anything but the approved commit. Argo CD pulls from Git itself and is told which
revision to sync.

Long waits refresh the worker's lease; if another worker takes the deployment over,
LeaseLost is raised and this worker stands down without recording an outcome.
"""

import asyncio
import base64
import json
import logging
import os
import shlex
import tempfile
from dataclasses import dataclass
from typing import Any, Awaitable, Dict, Optional

import httpx

from core.settings import settings
from services.deploy_config import DEFAULT_FACT_COMMANDS
from plugins import registry as plugin_registry
from services import queue

logger = logging.getLogger(__name__)

MAX_ARCHIVE_BYTES = int(os.getenv("DEPLOY_MAX_ARCHIVE_MB", "100")) * 1024 * 1024


@dataclass
class Outcome:
    state: str  # succeeded | failed | timeout
    logs: str = ""
    error: Optional[str] = None
    summary: Optional[Dict[str, Any]] = None


class LeaseLost(Exception):
    """Another worker reclaimed the deployment."""


async def _heartbeat(deployment_id: str) -> None:
    if not await asyncio.to_thread(queue.heartbeat, deployment_id):
        raise LeaseLost(deployment_id)


async def _keeping_lease(deployment_id: str, awaitable: Awaitable):
    """Await something slow while refreshing the lease at the poll interval."""
    task = asyncio.ensure_future(awaitable)
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=settings.deployment_poll_interval_seconds)
            if done:
                return task.result()
            await _heartbeat(deployment_id)
    finally:
        if not task.done():
            task.cancel()


async def fetch_source(config: Dict[str, Any]) -> bytes:
    source = config.get("source") or {}
    if source.get("platform") != "gitlab":
        raise ValueError(f"Cannot fetch source from {source.get('platform')!r}")
    gitlab = plugin_registry.get_plugin("gitlab_cicd")
    if gitlab is None:
        raise RuntimeError("The gitlab_cicd plugin is not loaded; cannot fetch the repository")
    return await gitlab.fetch_archive(source["project_id"], config["commit_sha"], MAX_ARCHIVE_BYTES)


# --- Governed runners ----------------------------------------------------------

def runner_required() -> bool:
    """DEPLOY_REQUIRE_GOVERNED_RUNNER: every OpenTofu, Ansible and Taskfile deployment
    must name an approved runner (docs/GOVERNED_RUNNERS.md)."""
    return os.getenv("DEPLOY_REQUIRE_GOVERNED_RUNNER", "false").strip().lower() == "true"


def _governed_runner():
    plugin = plugin_registry.get_plugin("governed_runner")
    if plugin is None:
        raise RuntimeError("These deploy settings name a governed runner (settings.runner_id), "
                           "but the governed_runner plugin is not enabled")
    return plugin


def _without_runner(executor: str) -> Optional["Outcome"]:
    if runner_required():
        return Outcome("failed", error=f"DEPLOY_REQUIRE_GOVERNED_RUNNER is set and these {executor} deploy settings "
                                       "name no runner (settings.runner_id)")
    return None


# --- Ansible and Taskfile via Receptor ---------------------------------------

def _diffplane_vars(deployment, config: Dict[str, Any]) -> Dict[str, str]:
    """What is running, for playbooks and tasks that want to record it."""
    return {
        "diffplane_change_id": deployment.change_id,
        "diffplane_deployment_id": deployment.deployment_id,
        "diffplane_environment": deployment.environment,
        "diffplane_commit_sha": config["commit_sha"],
    }


async def run_ansible(deployment, config: Dict[str, Any], db) -> Outcome:
    s = config["settings"]
    # Facts are only worth gathering when something will keep them.
    facts = plugin_registry.get_plugin("ansible_facts")
    capture_facts = s.get("capture_facts", True) and facts is not None and facts.available
    return await _run_on_receptor(deployment, config, db, {
        "mode": "playbook",
        "playbook": s["playbook"],
        "inventory": s.get("inventory"),
        "limit": s.get("limit"),
        "requirements": s.get("galaxy_requirements"),
        "extravars": {**s.get("extra_vars", {}), **_diffplane_vars(deployment, config)},
        "capture_facts": capture_facts,
        "fact_commands": s.get("fact_commands", DEFAULT_FACT_COMMANDS) if capture_facts else {},
        # "repository": also gather what the playbook's code manages (factplan).
        "fact_plan_mode": s.get("fact_plan", "repository"),
    })


def _fact_plan(job: Dict[str, Any], archive: bytes) -> Dict[str, Any]:
    """What to gather: the configured commands, plus what the code calls for."""
    commands = job.get("fact_commands") or {}
    if job.get("fact_plan_mode") == "manual":
        return {"playbook": job["playbook"], "fact_modules": [], "files": [],
                "commands": {name: {"argv": shlex.split(cmd)} for name, cmd in commands.items()}}
    from plugins.ansible_facts.factplan import build
    return build(archive, job["playbook"], commands)


def _take_facts(deployment, config: Dict[str, Any], db, logs: str, status: Optional[str] = None):
    """Store the fact blocks in a job's output and return the logs without them.
    Facts are a record of the deployment, not part of its outcome: a failure to
    store them is logged and the deployment's result stands."""
    facts_plugin = plugin_registry.get_plugin("ansible_facts")
    if facts_plugin is None or "DIFFPLANE-FACTS-BEGIN" not in (logs or ""):
        return logs, None
    from plugins.ansible_facts.capture import split_logs
    logs, blocks = split_logs(logs)
    try:
        return logs, facts_plugin.ingest(db, deployment, config.get("commit_sha"), blocks, status)
    except Exception as e:
        db.rollback()
        logger.error("Could not store facts of deployment %s: %s", deployment.deployment_id, e, exc_info=True)
        return logs, {"error": str(e)[:300]}


async def run_task(deployment, config: Dict[str, Any], db) -> Outcome:
    s = config["settings"]
    return await _run_on_receptor(deployment, config, db, {
        "mode": "task",
        "task": s["task"],
        "taskfile": s["taskfile"],
        "dir": s["dir"],
        "vars": s.get("vars", {}),
        "assume_yes": s.get("assume_yes", True),
        "requirements": s.get("galaxy_requirements"),
        # Exposed to the task as environment variables (DIFFPLANE_COMMIT_SHA, ...).
        "env": {k.upper(): v for k, v in _diffplane_vars(deployment, config).items()},
    })


async def _run_on_receptor(deployment, config: Dict[str, Any], db, job: Dict[str, Any]) -> Outcome:
    s = config["settings"]
    runner_info = None
    node_id = s.get("target_node_id")
    if s.get("runner_id"):
        try:
            node_id, runner_info = _governed_runner().receptor_node(db, s["runner_id"])
        except Exception as e:
            return Outcome("failed", error=str(e))
    elif (refused := _without_runner(job["mode"])) is not None:
        return refused
    receptor_plugin = plugin_registry.get_plugin("ansible_receptor")
    if not receptor_plugin:
        raise RuntimeError("Ansible Receptor plugin not available")
    client = receptor_plugin.get_receptor_client()

    # Resume rather than resubmit when a reclaimed deployment already has a job.
    job_id = deployment.receptor_job_id
    if not job_id:
        archive = await _keeping_lease(deployment.deployment_id, fetch_source(config))
        job["commit_sha"] = config["commit_sha"]
        if job.get("capture_facts"):
            try:
                job["fact_plan"] = _fact_plan(job, archive)
            except Exception as e:
                # The plan only widens what is gathered; Ansible's facts still are.
                logger.error("Could not work out the fact plan for %s: %s", deployment.deployment_id, e, exc_info=True)
        # One base64 parameter: Receptor splits runtime parameters on whitespace.
        job_b64 = base64.b64encode(json.dumps(job).encode()).decode()
        with tempfile.NamedTemporaryFile(prefix="diffplane-src-", suffix=".tar.gz") as f:
            f.write(archive)
            f.flush()
            job_id = await client.submit_job(
                ["source=archive", f"job_b64={job_b64}"],
                payload_path=f.name,
                node_id=node_id,
            )
        deployment.receptor_job_id = job_id
        db.commit()

    max_polls = max(1, int(settings.deployment_timeout_seconds / settings.deployment_poll_interval_seconds))
    for _ in range(max_polls):
        await asyncio.sleep(settings.deployment_poll_interval_seconds)
        await _heartbeat(deployment.deployment_id)
        status = await client.get_job_status(job_id)
        state = status.get("State")
        if state in ("Succeeded", "Failed"):
            logs = await client.get_job_results(job_id)
            logs, facts = _take_facts(deployment, config, db, logs, state.lower())
            extra = {**({"facts": facts} if facts else {}),
                     **({"runner": {**runner_info, "node_id": node_id}} if runner_info else {})}
            if state == "Succeeded":
                return Outcome("succeeded", logs, summary={"state": "succeeded", "receptor_job_id": job_id, **extra})
            return Outcome("failed", logs, error=status.get("Detail") or status.get("Error") or f"{job['mode']} run failed",
                           summary={"state": "failed", "receptor_job_id": job_id, **extra} if extra else None)
    return Outcome("timeout", error=f"Deployment timed out after {settings.deployment_timeout_seconds}s")


# --- Terraform ---------------------------------------------------------------

def _terraform_address(executor_id: Optional[str], db) -> str:
    if executor_id:
        from plugins.terraform_executor.plugin import TerraformExecutor
        executor = db.query(TerraformExecutor).filter(TerraformExecutor.executor_id == executor_id).first()
        if executor is None:
            raise LookupError(f"Terraform executor {executor_id!r} is not registered")
        return executor.address
    return os.getenv("TERRAFORM_EXECUTOR_ADDRESS", "terraform-executor:8080")


def _state_backend():
    """The tfstate_backend plugin, when it is loaded. It is optional: nothing here
    imports it, it is reached through the plugin registry."""
    return plugin_registry.get_plugin("tfstate_backend")


async def run_terraform(deployment, config: Dict[str, Any], db) -> Outcome:
    s = config["settings"]
    if s.get("state"):
        backend = _state_backend()
        if backend is None:
            return Outcome("failed", error="These deploy settings keep the Terraform state in Diffplane "
                                           "(settings.state), but the tfstate_backend plugin is not enabled")
        try:
            tx = await asyncio.to_thread(
                backend.open_for_deployment, workspace=s["state"]["workspace"], scope=s["state"].get("scope"),
                change_id=deployment.change_id, environment=deployment.environment,
                deployment_id=deployment.deployment_id, triggered_by=deployment.triggered_by or "diffplane")
        except Exception as e:
            return Outcome("failed", error=f"Could not open a state transaction on "
                                           f"{s['state']['workspace']!r}: {getattr(e, 'message', e)}")
        outcome = None
        try:
            outcome = await _run_terraform(deployment, config, db, backend={
                "type": "http", "address": tx["address"], "username": tx["username"], "password": tx["password"]})
            return Outcome(outcome.state, outcome.logs, outcome.error,
                           {**(outcome.summary or {}), "state_workspace": s["state"]["workspace"],
                            "state_transaction": tx["tx_id"]})
        finally:
            # A lost lease leaves it open: the worker taking over runs the deployment
            # again, and the transaction expires on its own.
            if outcome is not None:
                try:
                    await asyncio.to_thread(backend.close_for_deployment, tx["tx_id"],
                                            succeeded=outcome.state == "succeeded",
                                            by=deployment.triggered_by or "diffplane")
                except Exception as e:
                    logger.error("Could not close state transaction %s: %s", tx["tx_id"], e)
    return await _run_terraform(deployment, config, db)


async def _run_terraform(deployment, config: Dict[str, Any], db, backend: Optional[Dict[str, str]] = None) -> Outcome:
    s = config["settings"]
    if s.get("runner_id"):
        try:
            result = await _governed_runner().run_opentofu(
                deployment, config, db, backend=backend,
                heartbeat=lambda: _heartbeat(deployment.deployment_id))
        except LeaseLost:
            raise
        except Exception as e:  # nothing ran: the runner was refused or could not start
            return Outcome("failed", error=str(e))
        return Outcome(result["state"], result["logs"], result["error"], result["summary"])
    refused = _without_runner("terraform")
    if refused is not None:
        return refused
    address = _terraform_address(s.get("executor_id"), db)
    url = address if address.startswith("http") else f"http://{address}"
    archive = await _keeping_lease(deployment.deployment_id, fetch_source(config))
    request = {
        "command": s["command"],
        "working_dir": s["working_dir"],
        "workspace": s.get("workspace"),
        "variables": s.get("variables", {}),
        "archive_b64": base64.b64encode(archive).decode(),
        # A worker that loses its lease drops the connection, but the executor's run
        # goes on; the worker taking over sends this again and gets that run's result
        # rather than applying twice (examples/terraform/terraform_server.py, run_once).
        "idempotency_key": f"{deployment.deployment_id}:{s['command']}",
    }
    if backend:
        # Terraform's http backend at a state transaction (examples/terraform/terraform_server.py).
        request["backend"] = backend

    async def call():
        async with httpx.AsyncClient(timeout=settings.deployment_timeout_seconds) as client:
            # The executor runs whatever archive it is sent, so it requires a token
            # (examples/terraform/terraform_server.py, EXECUTOR_TOKEN).
            token = os.getenv("TERRAFORM_EXECUTOR_TOKEN", "").strip()
            headers = {"Authorization": f"Bearer {token}"} if token else {}
            return await client.post(f"{url.rstrip('/')}/execute", json=request, headers=headers)

    try:
        response = await _keeping_lease(deployment.deployment_id, call())
    except httpx.TimeoutException:
        return Outcome("timeout", error=f"Terraform did not finish within {settings.deployment_timeout_seconds}s")
    try:
        body = response.json()
    except ValueError:
        body = {"output": response.text}
    output = body.get("output", "")
    if response.status_code == 200 and body.get("status") == "completed":
        return Outcome("succeeded", output, summary={"state": "succeeded", "command": s["command"]})
    return Outcome("failed", output, error=f"terraform {s['command']} failed (HTTP {response.status_code})")


# --- Argo CD -----------------------------------------------------------------

async def run_argocd(deployment, config: Dict[str, Any], db) -> Outcome:
    s = config["settings"]
    commit = config["commit_sha"]
    argocd = plugin_registry.get_plugin("argocd")
    if argocd is None or argocd.argocd_client is None:
        raise RuntimeError("The argocd plugin is not loaded")
    client = argocd.argocd_client
    await client.sync_application(s["application"], revision=commit, prune=s.get("prune", False))

    log = [f"Requested sync of {s['application']} to {commit}"]
    max_polls = max(1, int(settings.deployment_timeout_seconds / settings.deployment_poll_interval_seconds))
    for _ in range(max_polls):
        await asyncio.sleep(settings.deployment_poll_interval_seconds)
        await _heartbeat(deployment.deployment_id)
        status = await client.get_application_status(s["application"])
        if status.get("error"):
            return Outcome("failed", "\n".join(log), error=status["error"])
        op = status.get("operation_state") or {}
        phase = op.get("phase")
        op_revision = (op.get("syncResult") or {}).get("revision") or \
            ((op.get("operation") or {}).get("sync") or {}).get("revision")
        health = status.get("health_status")
        log.append(f"sync={status.get('sync_status')} health={health} phase={phase} revision={op_revision}")

        if phase and op_revision and op_revision != commit:
            continue  # still looking at an earlier operation
        if phase in ("Failed", "Error"):
            return Outcome("failed", "\n".join(log), error=op.get("message") or f"Sync {phase}")
        if health == "Degraded":
            return Outcome("failed", "\n".join(log), error="Application is Degraded after sync")
        synced = phase == "Succeeded" if phase else status.get("sync_status") == "Synced"
        if synced and health in ("Healthy", "Suspended", None):
            return Outcome("succeeded", "\n".join(log),
                           summary={"state": "succeeded", "application": s["application"], "revision": commit})
    return Outcome("timeout", "\n".join(log), error=f"Sync did not finish within {settings.deployment_timeout_seconds}s")


RUNNERS = {"ansible": run_ansible, "task": run_task, "terraform": run_terraform, "argocd": run_argocd}


async def run(deployment, db) -> Outcome:
    config = json.loads(deployment.executor_config)
    runner = RUNNERS.get(config.get("executor"))
    if runner is None:
        raise ValueError(f"Unknown executor {config.get('executor')!r}")
    return await runner(deployment, config, db)
