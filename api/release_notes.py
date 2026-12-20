"""Release notes in a compliance format (SOX, PCI DSS): generate, sign with a security key, export (PDF, evidence)."""

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from api.deps import get_audit_logger
from audit_log import AuditAction, AuditLogger
from core.db import get_db
from core.models import Change, ReleaseNotesDocument, ReleaseNotesSignature, SecurityKey
from core.security import require_role
from services import compliance_templates, release_notes, release_notes_pdf, security_keys

router = APIRouter(tags=["release-notes"])


def _doc(db, doc_id: str) -> ReleaseNotesDocument:
    doc = db.query(ReleaseNotesDocument).filter(ReleaseNotesDocument.id == doc_id).first()
    if doc is None:
        raise HTTPException(status_code=404, detail="Release notes not found")
    return doc


def _change(db, change_id: str):
    return db.query(Change).filter(Change.id == change_id).first()


def _view(db, doc: ReleaseNotesDocument, user: Dict) -> Dict[str, Any]:
    change = _change(db, doc.change_id)
    sigs = release_notes.signatures(db, doc)
    signed = {s.role: release_notes.signature_info(doc, s) for s in sigs}
    has_key = db.query(SecurityKey).filter(SecurityKey.username == user["username"]).count() > 0
    return {
        "id": doc.id, "change_id": doc.change_id, "sha256": doc.sha256, "commit_sha": doc.commit_sha,
        "template": doc.template, "template_title": compliance_templates.title(db, doc.template, doc.content),
        "content": doc.content, "created_by": doc.created_by, "created_at": doc.created_at.isoformat(),
        "has_security_key": has_key,
        "signer": {"username": user["username"], "name": user.get("name"), "role": user.get("role")},
        "roles": [{**{k: r[k] for k in ("role", "label", "min_role", "required")},
                   "signature": signed.get(r["role"]),
                   "can_sign": None if r["role"] in signed else release_notes.may_sign(db, doc, change, user, r["role"])}
                  for r in release_notes.SIGN_ROLES],
        "complete": all(r["role"] in signed for r in release_notes.REQUIRED_ROLES),
    }


@router.post("/api/changes/{change_id}/release-notes")
async def generate(change_id: str, body: Dict[str, Any] = Body(default={}), db: Session = Depends(get_db),
                   user: Dict = Depends(require_role("viewer"))):
    """Body (optional): {"mr_iid": 1118} for the notes of one open MR of the change;
    {"template": "pci_change_log"} for another compliance format (default: the
    repository's default format, else SOX)."""
    change = _change(db, change_id)
    if change is None:
        raise HTTPException(status_code=404, detail="Change not found")
    mr_iid = (body or {}).get("mr_iid")
    try:
        doc = await release_notes.generate(db, change, user["username"],
                                           int(mr_iid) if mr_iid not in (None, "") else None,
                                           (body or {}).get("template") or None)
    except (LookupError, ValueError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    return _view(db, doc, user)


@router.get("/api/changes/{change_id}/release-notes")
def versions(change_id: str, db: Session = Depends(get_db), user: Dict = Depends(require_role("viewer"))):
    docs = (db.query(ReleaseNotesDocument).filter(ReleaseNotesDocument.change_id == change_id)
            .order_by(ReleaseNotesDocument.created_at.desc()).all())
    signed = release_notes.signatures_by_document(db, docs)
    return [{"id": d.id, "sha256": d.sha256, "created_at": d.created_at.isoformat(), "created_by": d.created_by,
             "signatures": len(signed[d.id])} for d in docs]


@router.get("/api/release-notes")
def archive(include_unsigned: bool = Query(False), limit: int = Query(500, ge=1, le=2000),
            db: Session = Depends(get_db), user: Dict = Depends(require_role("viewer"))):
    """Every release notes document, newest first, with its signatures checked
    again: by default only those someone has signed."""
    query = db.query(ReleaseNotesDocument)
    if not include_unsigned:
        signed_ids = db.query(ReleaseNotesSignature.document_id).distinct()
        query = query.filter(ReleaseNotesDocument.id.in_(signed_ids))
    docs = query.order_by(ReleaseNotesDocument.created_at.desc()).limit(limit).all()
    changes = {c.id: c for c in db.query(Change).filter(Change.id.in_({d.change_id for d in docs})).all()} if docs else {}
    titles: Dict[str, str] = {}

    def template_title(d):
        if d.template not in titles:
            titles[d.template] = compliance_templates.title(db, d.template, d.content)
        return titles[d.template]

    signed = release_notes.signatures_by_document(db, docs)
    out = []
    for d in docs:
        sigs = [release_notes.signature_info(d, s) for s in signed[d.id]]
        roles = {s["role"] for s in sigs}
        change = changes.get(d.change_id)
        out.append({
            "id": d.id, "change_id": d.change_id, "sha256": d.sha256, "commit_sha": d.commit_sha,
            "template": d.template, "template_title": template_title(d),
            "created_by": d.created_by, "created_at": d.created_at.isoformat(),
            "repository": change and change.repository, "environment": change and change.environment,
            "change_status": change and change.status,
            "signatures": [{k: s[k] for k in ("role", "label", "username", "signed_at", "key_name", "user_verified")}
                           | {"valid": bool((s.get("verification") or {}).get("valid"))} for s in sigs],
            "required": len(release_notes.REQUIRED_ROLES),
            "required_signed": sum(1 for r in release_notes.REQUIRED_ROLES if r["role"] in roles),
            "complete": all(r["role"] in roles for r in release_notes.REQUIRED_ROLES),
            "all_valid": all((s.get("verification") or {}).get("valid") for s in sigs),
            "last_signed_at": max((s["signed_at"] for s in sigs if s["signed_at"]), default=None),
        })
    return out


@router.get("/api/release-notes/{doc_id}")
def get(doc_id: str, db: Session = Depends(get_db), user: Dict = Depends(require_role("viewer"))):
    return _view(db, _doc(db, doc_id), user)


@router.post("/api/release-notes/{doc_id}/sign/options")
def sign_options(doc_id: str, body: Dict[str, Any] = Body(...), db: Session = Depends(get_db),
                 user: Dict = Depends(require_role("viewer"))):
    doc = _doc(db, doc_id)
    try:
        return release_notes.signing_options(db, doc, _change(db, doc.change_id), user, str(body.get("role") or ""))
    except (release_notes.SigningRefused, security_keys.SecurityKeyError) as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/api/release-notes/{doc_id}/sign")
def sign(doc_id: str, body: Dict[str, Any] = Body(...), db: Session = Depends(get_db),
         user: Dict = Depends(require_role("viewer")), audit: AuditLogger = Depends(get_audit_logger)):
    doc = _doc(db, doc_id)
    try:
        sig = release_notes.sign(db, doc, _change(db, doc.change_id), user, str(body.get("request_id") or ""),
                                 body.get("credential") or {})
    except (release_notes.SigningRefused, security_keys.SecurityKeyError) as e:
        audit.log_denial(actor=user["username"], action=AuditAction.RELEASE_NOTES_SIGN, reason=str(e),
                         actor_role=user["role"], resource_type="release_notes", resource_id=doc.id)
        raise HTTPException(status_code=400, detail=str(e))
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Someone signed for that role at the same time")
    audit.log_success(actor=user["username"], action=AuditAction.RELEASE_NOTES_SIGN, actor_role=user["role"],
                      resource_type="release_notes", resource_id=doc.id,
                      details={"change_id": doc.change_id, "role": sig.role, "sha256": doc.sha256,
                               "key": sig.key_name, "user_verified": sig.user_verified})
    return _view(db, doc, user)


@router.get("/api/release-notes/{doc_id}/evidence")
def evidence(doc_id: str, db: Session = Depends(get_db), user: Dict = Depends(require_role("viewer"))):
    doc = _doc(db, doc_id)
    return release_notes.evidence(doc, release_notes.signatures(db, doc))


@router.get("/api/release-notes/{doc_id}/pdf")
def pdf(doc_id: str, db: Session = Depends(get_db), user: Dict = Depends(require_role("viewer"))):
    doc = _doc(db, doc_id)
    sigs = release_notes.signatures(db, doc)
    data = release_notes_pdf.render(
        {"id": doc.id, "change_id": doc.change_id, "sha256": doc.sha256, "content": doc.content,
         "created_at": doc.created_at.isoformat(), "created_by": doc.created_by},
        [release_notes.signature_info(doc, s) for s in sigs], release_notes.shown_roles({s.role for s in sigs}),
        release_notes.evidence(doc, sigs)["signatures"])
    safe = "".join(c if c.isalnum() or c in "-_." else "-" for c in doc.change_id)[:80]
    return Response(content=data, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="release-notes-{safe}-{doc.sha256[:8]}.pdf"'})
