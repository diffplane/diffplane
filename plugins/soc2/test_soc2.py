#!/usr/bin/env python3
"""
Tests for the SOC2 framework pack and the compliance core it registers with.
"""
import os
import sys
import unittest

# Set test environment
os.environ["DATABASE_URL"] = "sqlite:///./test_soc2.db"
os.environ["AUTH_MODE"] = "basic"

# Add parent directories to sys.path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

# Import custom compilers for SQLite compatibility with PostgreSQL types
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.dialects.postgresql import JSONB, ARRAY

@compiles(JSONB, "sqlite")
def compile_jsonb_sqlite(type_, compiler, **kw):
    return "JSON"

@compiles(ARRAY, "sqlite")
def compile_array_sqlite(type_, compiler, **kw):
    return "TEXT"

from main import app
from core import Base as MainBase, get_db
import audit_log
import webhook_replay_protection

class TestSOC2Compliance(unittest.TestCase):
    
    @classmethod
    def setUpClass(cls):
        cls.engine = create_engine("sqlite:///./test_soc2.db")
        cls.SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=cls.engine)
        
        # Reset and create tables
        MainBase.metadata.drop_all(bind=cls.engine)
        audit_log.Base.metadata.drop_all(bind=cls.engine)
        webhook_replay_protection.Base.metadata.drop_all(bind=cls.engine)
        
        # One Base covers every table now (core.db.Base); this used to need
        # three separate create_all calls, one per declarative_base().
        MainBase.metadata.create_all(bind=cls.engine)
        
        cls.client_context = TestClient(app)
        cls.client = cls.client_context.__enter__()
        
        # Authenticate
        login_response = cls.client.post("/login", data={"username": "admin", "password": "adminpass"})
        assert login_response.status_code == 200
        cls.cookies = cls.client.cookies.get("diffplane_auth")

    @classmethod
    def tearDownClass(cls):
        MainBase.metadata.drop_all(bind=cls.engine)
        audit_log.Base.metadata.drop_all(bind=cls.engine)
        webhook_replay_protection.Base.metadata.drop_all(bind=cls.engine)
        if os.path.exists("test_soc2.db"):
            os.remove("test_soc2.db")
        cls.client_context.__exit__(None, None, None)

    def _login(self, username, password):
        self.client.cookies.clear()
        res = self.client.post("/login", data={"username": username, "password": password})
        assert res.status_code == 200
        # /login redirects, so the cookie is on the client's jar, not the final response.
        return self.client.cookies.get("diffplane_auth")

    def _request(self, method, path, cookies, **kwargs):
        # The client keeps one cookie jar, so acting as two users means swapping it.
        self.client.cookies.clear()
        self.client.cookies.set("diffplane_auth", cookies)
        return getattr(self.client, method)(path, **kwargs)

    def test_soc2_framework_registered(self):
        res = self._request("get", "/api/plugins/soc2/health", cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["name"], "soc2")

        res = self._request("get", "/api/compliance/frameworks", cookies=self.cookies)
        self.assertIn("SOC2", [f["name"] for f in res.json()["frameworks"]])

        res = self._request("get", "/api/compliance/controls?framework=SOC2", cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        codes = [c["control_code"] for c in res.json()]
        self.assertIn("CC6.1", codes)
        self.assertIn("CC8.1", codes)

    def test_evidence_review_and_attestation(self):
        editor = self._login("editor", "editorpass")
        base = "/api/compliance"

        res = self._request("post", f"{base}/controls", cookies=self.cookies, json={
            "control_code": "CC9.9",
            "title": "Continuous Availability Monitoring",
            "description": "Availability metrics are checked before and after every production build.",
            "category": "System Operations",
        })
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["framework"], "custom")

        # Nothing approved yet, so there is nothing to attest.
        res = self._request("post", f"{base}/attestations/sign", json={"control_code": "CC9.9"}, cookies=self.cookies)
        self.assertEqual(res.status_code, 400)

        # A caller-supplied "approved" is ignored: evidence always starts pending.
        res = self._request("post", f"{base}/evidence", cookies=editor, json={
            "control_code": "CC9.9",
            "source_type": "opa",
            "source_id": "change-smoke-test-1",
            "details": {"evaluation_status": "passed"},
            "status": "approved",
        })
        self.assertEqual(res.status_code, 200)
        evidence = res.json()
        self.assertEqual(evidence["status"], "pending_review")
        self.assertEqual(evidence["submitted_by"], "editor")
        self.assertIsNotNone(evidence["evidence_signature"])

        # The submitter cannot review their own evidence.
        res = self._request("post", f"{base}/evidence", cookies=self.cookies, json={
            "control_code": "CC9.9", "source_type": "manual", "source_id": "admin-own",
        })
        own_id = res.json()["id"]
        res = self._request("post", f"{base}/evidence/{own_id}/review", json={"decision": "approved"}, cookies=self.cookies)
        self.assertEqual(res.status_code, 403)

        # An editor cannot review at all.
        res = self._request("post", f"{base}/evidence/{evidence['id']}/review", json={"decision": "approved"}, cookies=editor)
        self.assertEqual(res.status_code, 403)

        res = self._request("post", f"{base}/evidence/{evidence['id']}/review",
                               json={"decision": "approved", "comment": "checked"}, cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["status"], "approved")
        self.assertEqual(res.json()["reviewed_by"], "admin")

        # Reviewing twice is refused.
        res = self._request("post", f"{base}/evidence/{evidence['id']}/review", json={"decision": "rejected"}, cookies=self.cookies)
        self.assertEqual(res.status_code, 400)

        res = self._request("post", f"{base}/attestations/sign", json={"control_code": "CC9.9"}, cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["control_code"], "CC9.9")
        self.assertEqual(res.json()["signed_by"], "admin")

        res = self._request("get", f"{base}/attestations", cookies=self.cookies)
        self.assertEqual(res.json()[0]["control_code"], "CC9.9")

        res = self._request("get", f"{base}/attestations/verify", cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["chain"]["valid"])

    def test_legacy_plugin_paths_still_served(self):
        res = self._request("get", "/api/plugins/attestation_ledged_soc2/controls", cookies=self.cookies)
        self.assertEqual(res.status_code, 200)

if __name__ == "__main__":
    unittest.main()
