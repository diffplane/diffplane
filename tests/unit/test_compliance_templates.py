"""Compliance formats: custom templates and each repository's default."""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import ComplianceTemplate, RepositoryReleaseTemplate
from services import compliance_templates as ct

REPO = "https://gitlab.example.com/team/app"


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    for model in (ComplianceTemplate, RepositoryReleaseTemplate):
        model.__table__.create(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


def test_builtins_are_listed_first_and_cannot_be_changed(db):
    keys = [t["key"] for t in ct.list_all(db)]
    assert keys[:2] == ["sox_release_notes", "pci_change_log"]
    assert set(ct.BUILTIN) <= set(keys)
    with pytest.raises(PermissionError):
        ct.update(db, "sox_release_notes", "x", "", "[CHANGE_ID]", "admin")
    with pytest.raises(PermissionError):
        ct.delete(db, "pci_change_log")


def test_create_edit_delete_custom_template(db):
    row = ct.create(db, "CAB Record", "ours", "# CAB [CHANGE_ID]\n[SIGN_OFF_ROLES]", "alice")
    assert row.key == "custom_cab_record"
    assert ct.create(db, "CAB record!", "", "[DATE]", "alice").key == "custom_cab_record_2"
    assert ct.content(db, row.key).startswith("# CAB")
    ct.update(db, row.key, "CAB Record v2", "", "# v2 [CHANGE_ID]", "bob")
    assert ct.title(db, row.key) == "CAB Record v2"
    with pytest.raises(ValueError):
        ct.update(db, row.key, "CAB", "", "[NOT_A_FIELD]", "bob")
    ct.delete(db, row.key)
    with pytest.raises(LookupError):
        ct.content(db, row.key)
    assert ct.title(db, row.key, "# v2 chg-1\n...") == "v2 chg-1 (template deleted)"


def test_repository_default(db):
    assert ct.default_for(db, REPO) == "sox_release_notes"
    with pytest.raises(LookupError):
        ct.set_default(db, REPO, "nope", "admin")
    ct.set_default(db, REPO, "dora_ict_change", "admin")
    assert ct.default_for(db, REPO) == "dora_ict_change"
    assert ct.default_for(db, "https://other") == "sox_release_notes"

    custom = ct.create(db, "Ours", "", "[CHANGE_ID]", "admin")
    assert ct.set_default(db, REPO, custom.key, "admin") == "dora_ict_change"
    with pytest.raises(ValueError, match="default template of"):
        ct.delete(db, custom.key)
    ct.set_default(db, REPO, None, "admin")
    assert ct.default_for(db, REPO) == "sox_release_notes"
    ct.delete(db, custom.key)
