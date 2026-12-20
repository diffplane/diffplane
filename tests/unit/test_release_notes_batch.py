"""Release notes lists read every document's signatures in one query."""

from datetime import datetime, timedelta

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from core.models import ReleaseNotesDocument, ReleaseNotesSignature
from services import release_notes


def _sig(doc_id, role, minutes):
    return ReleaseNotesSignature(document_id=doc_id, role=role, username=role, credential_id="c", public_key="k",
                                 nonce="n", authenticator_data="a", client_data_json="j", signature="s",
                                 user_verified=True, signed_at=datetime(2026, 1, 1) + timedelta(minutes=minutes))


def test_signatures_by_document_matches_signatures_in_one_query():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    for model in (ReleaseNotesDocument, ReleaseNotesSignature):
        model.__table__.create(engine)
    db = sessionmaker(bind=engine)()
    docs = [ReleaseNotesDocument(id=f"d{i}", change_id="CHG-1", template="t", content="c", sha256=f"h{i}",
                                 created_by="u") for i in range(3)]
    db.add_all(docs)
    db.add_all([_sig("d0", "qa", 5), _sig("d0", "owner", 1), _sig("d2", "owner", 3)])
    db.commit()
    docs = db.query(ReleaseNotesDocument).order_by(ReleaseNotesDocument.id).all()  # as the list routes load them

    statements = []
    event.listen(engine, "before_cursor_execute", lambda c, cur, stmt, *a: statements.append(stmt))
    batched = release_notes.signatures_by_document(db, docs)
    assert len(statements) == 1
    assert {k: [s.role for s in v] for k, v in batched.items()} == {"d0": ["owner", "qa"], "d1": [], "d2": ["owner"]}
    for d in docs:
        assert [s.id for s in batched[d.id]] == [s.id for s in release_notes.signatures(db, d)]
    assert release_notes.signatures_by_document(db, []) == {}
