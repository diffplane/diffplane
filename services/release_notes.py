"""Release notes (SOX, PCI DSS, ...): generated from Diffplane's records, frozen, and signed with
hardware security keys (services.security_keys) instead of handwritten signatures.

A document is generated once per distinct content (change_id + SHA-256) and never
edited; a signature is over its SHA-256 and the role signed for. What the notes
state comes from records: approvals, deployments, pipeline, policy and security
results. Where Diffplane has no record, they say so instead of asserting it.
"""

import hashlib
import json
import secrets
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from core import policy as core_policy
from core.models import Change, Deployment, ReleaseNotesDocument, ReleaseNotesSignature
from core.security import ROLE_LEVELS
from core.settings import settings
from services import approvals as approvals_service
from services import compliance_templates
from services import security_keys
from services import targets as targets_service
from services.policy_check import evaluate_change_policy
from plugins import registry as plugin_registry

# The compliance formats (SOX, PCI DSS, SOC 2, ... and admins' own) are in
# services.compliance_templates; a repository may have its own default.
TEMPLATE = compliance_templates.DEFAULT

# Who signs, in order. min_role: the Diffplane role needed. author_ok: whether an
# author of the change (services.approvals.change_authors) may sign for the role;
# everyone but the developer must be someone else (four eyes). required: the
# sign-off is complete once every required role has signed; the others are
# optional extra signatures a signer can pick.
SIGN_ROLES: List[Dict[str, Any]] = [
    {"role": "developer", "label": "Developer", "min_role": "editor", "author_ok": True, "required": True},
    {"role": "devops", "label": "DevOps Engineer", "min_role": "editor", "author_ok": False, "required": False},
    {"role": "qa", "label": "QA/Verifier", "min_role": "editor", "author_ok": False, "required": True},
    {"role": "ciso", "label": "CISO", "min_role": "admin", "author_ok": False, "required": False},
    {"role": "compliance", "label": "Compliance Officer", "min_role": "admin", "author_ok": False, "required": True},
]
ROLE_BY_KEY = {r["role"]: r for r in SIGN_ROLES}
REQUIRED_ROLES = [r for r in SIGN_ROLES if r["required"]]


def shown_roles(signed_roles) -> List[Dict[str, Any]]:
    """The rows of a sign-off table: the required roles plus optional ones that were signed."""
    return [r for r in SIGN_ROLES if r["required"] or r["role"] in signed_roles]


class SigningRefused(ValueError):
    pass


def _payload(change) -> Dict[str, Any]:
    p = change.payload
    if isinstance(p, str):
        try:
            p = json.loads(p or "{}")
        except ValueError:
            p = {}
    return p or {}


def _impact(payload: Dict[str, Any]) -> str:
    plan = payload.get("plan_summary")
    if not plan:
        return "No plan output was ingested for this change."
    counts = {k: len(plan.get(k) or []) for k in ("add", "change", "destroy", "replace")}
    text = ", ".join(f"{n} to {k}" for k, n in counts.items())
    return f"Plan: {text}." + (" Includes destructive actions." if counts["destroy"] or counts["replace"]
                               else " No destructive actions in the plan.")


def _security(security: Optional[Dict[str, Any]]) -> str:
    if not security or not security.get("scanned"):
        return "No security scan results for this commit."
    counts = ", ".join(f"{security.get(k)} {k}" for k in ("critical", "high") if security.get(k)) or "no high/critical"
    reasons = "; ".join(security.get("reasons") or [])
    level = security.get("level", "unknown").upper()
    out = f"{level} ({counts})" + (f": {reasons}" if reasons else "")
    # Bound into the signed notes: what was accepted, and the exact SBOM shipped.
    extra = [f"fix deadlines {str(security.get('grace_status') or 'pass').upper()}"]
    if security.get("mitigated"):
        extra.append(f"{security['mitigated']} finding(s) mitigated (approved by a security approver)")
    if security.get("sbom_sha256"):
        extra.append(f"SBOM: {security.get('sbom_components')} components, CycloneDX sha256 {security['sbom_sha256']}")
    return out + ". " + "; ".join(extra) + "."


def _policy(result: Dict[str, Any]) -> str:
    if result.get("policy_engine_available") is False:
        return ("- **OPA Decision Status**: NOT EVALUATED - the policy engine was unavailable. "
                "This document does not evidence a policy check.")
    denials = ", ".join(result.get("deny") or []) or "None"
    return "\n".join([
        f"- **OPA Decision Status**: {'PASS' if result.get('allow') else 'DENIED'}",
        f"- **Requires Approval**: {'Yes' if result.get('requires_approval') else 'No'}",
        f"- **Policy Reason**: {result.get('approval_reason') or 'N/A'}",
        f"- **Denial Violations**: {denials}",
        f"- **Required Approvers**: {result.get('required_approvers') or 1} (distinct people, not the author)",
    ])


def _tests(change, payload: Dict[str, Any]) -> str:
    pipeline = payload.get("latest_pipeline") or {}
    if pipeline.get("status"):
        ref = f" (pipeline #{pipeline['id']})" if pipeline.get("id") else ""
        return f"{pipeline['status'].upper()}{ref}"
    if "tests_passed" in payload:
        return "PASSED (reported with the change)" if payload["tests_passed"] else "FAILED (reported with the change)"
    return "No test result recorded for this change."


def _peer_review(states: List[Dict[str, Any]], commit: Optional[str]) -> str:
    on = f" for commit {commit[:8]}" if commit else ""
    parts = []
    for s in states:
        who = ", ".join(s["approved_by"]) or "nobody yet"
        parts.append(f"{s['label']}: {s['approvals_collected']} of {s['required_approvers']} ({who})")
    return "; ".join(parts) + on


def _deployments(deps: List[Deployment]) -> str:
    if not deps:
        return "None yet."
    return "; ".join(
        f"{targets_service.label(d.environment)} {d.status}"
        f"{' at ' + d.commit_sha[:8] if d.commit_sha else ''}"
        f" on {(d.completed_at or d.triggered_at).strftime('%Y-%m-%d %H:%M')} UTC by {d.triggered_by}"
        for d in deps[:10])


def _rollback_tested(deps: List[Deployment]) -> str:
    done = [d for d in deps if d.deployment_id.startswith("dep-rb-") and d.status == "succeeded"]
    if not done:
        return "Not evidenced: Diffplane has no successful rollback recorded for this change."
    d = done[0]
    return f"Yes: rollback {d.deployment_id} succeeded in {targets_service.label(d.environment)} on {(d.completed_at or d.triggered_at).strftime('%Y-%m-%d')}."


def merge_request(payload: Dict[str, Any], mr_iid: Optional[int]) -> Optional[Dict[str, Any]]:
    """The open MR of a release Change the notes are for; None for the whole release branch."""
    if mr_iid is None:
        return None
    for mr in payload.get("merge_requests") or []:
        if mr.get("iid") == mr_iid:
            return mr
    raise LookupError(f"!{mr_iid} is not an open merge request of this change")


async def commit_history(payload: Dict[str, Any], mr: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The commits since the repository's newest tag, on the MR's source branch
    (or the release branch), read from GitLab when the notes are generated."""
    ref = (mr or {}).get("source_branch") or payload.get("branch")
    project_id = payload.get("project_id")
    if payload.get("platform") != "gitlab" or not project_id or not ref:
        return {"error": "This change is not from a monitored GitLab project, so Diffplane has no commit history for it."}
    gitlab = plugin_registry.get_plugin("gitlab_cicd")
    if gitlab is None:
        return {"error": "The gitlab_cicd plugin is not loaded; commit history unavailable."}
    try:
        return await gitlab.commits_since_latest_tag(project_id, ref)
    except Exception as e:  # GitLab down or the branch gone: say so in the notes
        return {"ref": ref, "error": f"Could not read the commits of {ref} from GitLab: {e}"}


def _commit_range(history: Dict[str, Any]) -> str:
    if history.get("error"):
        return history["error"]
    head = (history.get("head") or "")[:8]
    tag = history.get("tag")
    since = (f"tag `{tag['name']}` ({tag['sha'][:8] if tag.get('sha') else '?'}, {tag['at'][:10]})"
             if tag else "the first commit (the repository has no tags)")
    return (f"{len(history['commits'])} commit(s) on `{history['ref']}` from {since} to `{head}`"
            + (f"; only the newest {len(history['commits'])} are listed" if history.get("truncated") else ""))


def _commits(history: Dict[str, Any]) -> str:
    if history.get("error"):
        return "- None listed (see Commit Range)."
    if not history["commits"]:
        return "- No commits since the tag."
    return "\n".join(
        f"- `{c.get('short_id') or c['id'][:8]}` {(c.get('title') or '').strip()}"
        f" ({c.get('author_name') or 'unknown'}, {(c.get('committed_date') or c.get('created_at') or '')[:10]})"
        for c in history["commits"])


async def build_content(db, change: Change, today: Optional[str] = None, mr_iid: Optional[int] = None,
                        template_key: Optional[str] = None) -> str:
    """The notes in the given format (default: the repository's default format)."""
    template = compliance_templates.content(db, template_key or compliance_templates.default_for(db, change.repository))
    payload = _payload(change)
    mr = merge_request(payload, mr_iid)
    history = await commit_history(payload, mr)
    policy = await evaluate_change_policy(db, change)
    states = await approvals_service.target_states(db, change)
    commit = approvals_service.change_commit(change)
    deps = (db.query(Deployment).filter(Deployment.change_id == change.id)
            .order_by(Deployment.triggered_at.desc()).all())
    security = core_policy.risk_input_for_change(change).get("security")
    targets = targets_service.change_targets(change)
    requester = change.author or payload.get("author") or payload.get("requester") or "unattributed"
    values = {
        "CHANGE_ID": change.id,
        "DATE": today or datetime.utcnow().strftime("%Y-%m-%d"),
        "ENVIRONMENT": " -> ".join(targets_service.label(t) for t in targets) if len(targets) > 1
                       else (change.environment or "").upper(),
        "REQUESTER": requester,
        "SYSTEM": payload.get("project_path") or change.repository,
        "COMMIT": commit or "not tracked",
        "MERGE_REQUEST": (f"!{mr['iid']} {mr.get('title') or ''} ({mr.get('source_branch')} -> "
                          f"{mr.get('target_branch')}, {mr.get('author') or 'unknown'})" if mr
                          else f"none: the whole release branch {payload.get('branch') or ''}".rstrip()),
        "COMMIT_RANGE": _commit_range(history),
        "COMMITS": _commits(history),
        "RISK_SCORE": str(policy.get("risk_score", change.risk_score)),
        "RISK_LEVEL": str(policy.get("risk_level") or "unknown").upper(),
        "IMPACT": _impact(payload),
        "SECURITY": _security(security),
        "POLICY_CHECKS": _policy(policy),
        "TEST_STATUS": _tests(change, payload),
        "PEER_REVIEW": _peer_review(states, commit),
        "DEPLOYMENTS": _deployments(deps),
        "ROLLBACK_TESTED": _rollback_tested(deps),
        "SIGN_OFF_ROLES": "\n".join(f"- **{r['label']}**: security key signature" for r in REQUIRED_ROLES),
    }
    # One pass, so a value that itself contains "[RISK_LEVEL]" (a commit title) stays as written.
    return compliance_templates.PLACEHOLDER_RE.sub(lambda m: values.get(m.group(1), m.group(0)), template)


async def generate(db, change: Change, username: str, mr_iid: Optional[int] = None,
                   template_key: Optional[str] = None) -> ReleaseNotesDocument:
    """The document for the change (or one of its open MRs) in the given compliance
    format, as it stands now: an existing one when the content is unchanged (so
    signatures already given still apply), else a new one."""
    template_key = template_key or compliance_templates.default_for(db, change.repository)
    content = await build_content(db, change, mr_iid=mr_iid, template_key=template_key)
    digest = hashlib.sha256(content.encode()).hexdigest()
    doc = (db.query(ReleaseNotesDocument)
           .filter(ReleaseNotesDocument.change_id == change.id, ReleaseNotesDocument.sha256 == digest).first())
    if doc:
        return doc
    doc = ReleaseNotesDocument(id=uuid.uuid4().hex, change_id=change.id, template=template_key, content=content,
                               sha256=digest, commit_sha=approvals_service.change_commit(change),
                               created_by=username)
    db.add(doc)
    db.commit()
    db.refresh(doc)
    return doc


def signatures(db, doc: ReleaseNotesDocument) -> List[ReleaseNotesSignature]:
    return (db.query(ReleaseNotesSignature).filter(ReleaseNotesSignature.document_id == doc.id)
            .order_by(ReleaseNotesSignature.signed_at).all())


def signatures_by_document(db, docs: List[ReleaseNotesDocument]) -> Dict[int, List[ReleaseNotesSignature]]:
    """signatures() for many documents in one query (lists of up to 2000)."""
    out: Dict[int, List[ReleaseNotesSignature]] = {d.id: [] for d in docs}
    if not docs:
        return out
    rows = (db.query(ReleaseNotesSignature).filter(ReleaseNotesSignature.document_id.in_(list(out)))
            .order_by(ReleaseNotesSignature.signed_at).all())
    for row in rows:
        out[row.document_id].append(row)
    return out


def may_sign(db, doc: ReleaseNotesDocument, change: Optional[Change], user: Dict[str, Any], role: str) -> Optional[str]:
    """None if `user` may sign `doc` as `role`, else why not."""
    spec = ROLE_BY_KEY.get(role)
    if spec is None:
        return "Unknown role"
    if ROLE_LEVELS.get(user.get("role"), 0) < ROLE_LEVELS[spec["min_role"]]:
        return f"Signing as {spec['label']} needs the {spec['min_role']} role"
    existing = signatures(db, doc)
    if any(s.role == role for s in existing):
        return f"{spec['label']} has already signed"
    if any(s.username == user["username"] for s in existing):
        return "You have already signed this document (each role needs a different person)"
    if not spec["author_ok"] and change is not None and \
            user["username"] in approvals_service.change_authors(db, change):
        return f"An author of the change cannot sign as {spec['label']}"
    return None


def signing_options(db, doc, change, user, role) -> Dict[str, Any]:
    reason = may_sign(db, doc, change, user, role)
    if reason:
        raise SigningRefused(reason)
    nonce = secrets.token_hex(16)
    return security_keys.authentication_options(
        db, user["username"], "sign", challenge=security_keys.signing_challenge(doc.sha256, role, nonce),
        context={"document_id": doc.id, "role": role, "nonce": nonce})


def sign(db, doc, change, user, request_id: str, credential: Dict[str, Any]) -> ReleaseNotesSignature:
    key, challenge, details = security_keys.authenticate(db, user["username"], "sign", request_id, credential)
    context = json.loads(challenge.context or "{}")
    if context.get("document_id") != doc.id:
        raise SigningRefused("That request was for another document")
    role = context.get("role")
    reason = may_sign(db, doc, change, user, role)   # again: someone may have signed meanwhile
    if reason:
        raise SigningRefused(reason)
    sig = ReleaseNotesSignature(
        document_id=doc.id, role=role, username=user["username"], key_name=key.name,
        credential_id=key.credential_id, public_key=key.public_key, aaguid=key.aaguid,
        attestation_subject=key.attestation_subject, nonce=context["nonce"],
        authenticator_data=details["authenticator_data"], client_data_json=details["client_data_json"],
        signature=details["signature"], user_verified=details["user_verified"], sign_count=details["sign_count"])
    db.add(sig)
    db.commit()
    db.refresh(sig)
    return sig


def signature_info(doc, sig: ReleaseNotesSignature, check: bool = True) -> Dict[str, Any]:
    out = {
        "role": sig.role, "label": ROLE_BY_KEY.get(sig.role, {}).get("label", sig.role),
        "username": sig.username, "signed_at": sig.signed_at and sig.signed_at.isoformat(),
        "key_name": sig.key_name, "aaguid": sig.aaguid,
        "maker": security_keys.maker(sig.attestation_subject, None),
        "user_verified": sig.user_verified, "credential_id": sig.credential_id,
    }
    if check:
        out["verification"] = security_keys.verify_stored_signature(doc.sha256, sig)
    return out


def evidence(doc, sigs: List[ReleaseNotesSignature]) -> Dict[str, Any]:
    """Everything needed to verify the signatures without Diffplane."""
    return {
        "document": {"id": doc.id, "change_id": doc.change_id, "sha256": doc.sha256, "commit": doc.commit_sha,
                     "created_at": doc.created_at.isoformat(), "created_by": doc.created_by,
                     "content": doc.content},
        "how_to_verify": (
            "For each signature: challenge = SHA-256(b'diffplane/release-notes/v1' + b'\\n' + sha256 + b'\\n' "
            "+ role + b'\\n' + nonce), where sha256 is the hex SHA-256 of the UTF-8 content. clientDataJSON "
            "must hold that challenge (base64url) with type webauthn.get; the signature, checked with the COSE "
            "public key, is over authenticatorData || SHA-256(clientDataJSON) (WebAuthn Level 2, section 7.2)."),
        "relying_party_id": settings.webauthn_rp_id,
        "signatures": [{
            "role": s.role, "username": s.username, "signed_at": s.signed_at.isoformat(), "nonce": s.nonce,
            "key_name": s.key_name, "aaguid": s.aaguid, "attestation_subject": s.attestation_subject,
            "credential_id": s.credential_id, "public_key_cose": s.public_key,
            "authenticator_data": s.authenticator_data, "client_data_json": s.client_data_json,
            "signature": s.signature, "user_verified": s.user_verified,
        } for s in sigs],
    }
