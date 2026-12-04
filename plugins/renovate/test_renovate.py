#!/usr/bin/env python3
"""
Unit tests for Renovate integration plugin.
"""
import os
import hmac
import hashlib
import json as _json
import sys
import unittest
from datetime import datetime

# Set test environment
os.environ["DATABASE_URL"] = "sqlite:///./test_renovate.db"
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
from plugins.renovate.plugin import RenovateConnection, RenovateUpdate

WEBHOOK_SECRET = os.environ.setdefault("RENOVATE_WEBHOOK_SECRET", "test-webhook-secret")


def _signed(payload, header="X-Renovate-Signature"):
    """Webhook endpoints verify signatures; an unsigned post is rejected with 401.

    Returns (body_bytes, headers) so the test signs exactly the bytes it sends.
    """
    body = _json.dumps(payload).encode()
    sig = hmac.new(WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
    return body, {header: sig, "Content-Type": "application/json"}


class TestRenovatePlugin(unittest.TestCase):
    
    @classmethod
    def setUpClass(cls):
        cls.engine = create_engine("sqlite:///./test_renovate.db")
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
        cls.cookies = login_response.cookies

    @classmethod
    def tearDownClass(cls):
        MainBase.metadata.drop_all(bind=cls.engine)
        audit_log.Base.metadata.drop_all(bind=cls.engine)
        webhook_replay_protection.Base.metadata.drop_all(bind=cls.engine)
        if os.path.exists("test_renovate.db"):
            os.remove("test_renovate.db")
        cls.client_context.__exit__(None, None, None)

    def test_renovate_endpoints(self):
        # 1. Register Connection
        payload = {
            "connection_name": "renovate-pr-sync",
            "repository": "my-org/my-repo",
            "webhook_secret": "secure-secret"
        }
        res = self.client.post("/api/plugins/renovate/connections", json=payload, cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["connection_name"], "renovate-pr-sync")
        
        # 2. List Connections
        res = self.client.get("/api/plugins/renovate/connections", cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertTrue(len(res.json()) > 0)
        
        # 3. Ingest Patch update (Auto-approves by default)
        patch_payload = {
            "connectionName": "renovate-pr-sync",
            "repository": "my-org/my-repo",
            "dependency": "requests",
            "oldVersion": "2.31.0",
            "newVersion": "2.31.1",
            "updateType": "patch",
            "prNumber": 14
        }
        res = self.client.post('/api/plugins/renovate/webhook', content=_signed(patch_payload)[0], headers=_signed(patch_payload)[1])
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["status"], "approved")
        
        # 4. Ingest Minor update (Goes to pending by default)
        minor_payload = {
            "connectionName": "renovate-pr-sync",
            "repository": "my-org/my-repo",
            "dependency": "requests",
            "oldVersion": "2.31.0",
            "newVersion": "2.32.0",
            "updateType": "minor",
            "prNumber": 15
        }
        res = self.client.post('/api/plugins/renovate/webhook', content=_signed(minor_payload)[0], headers=_signed(minor_payload)[1])
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["status"], "pending")
        
        # 5. List Updates
        res = self.client.get("/api/plugins/renovate/updates", cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertTrue(len(res.json()) >= 2)
        
        # 6. Manual Approve
        pending_id = None
        for update in res.json():
            if update["status"] == "pending":
                pending_id = update["id"]
                break
        self.assertIsNotNone(pending_id)
        
        res = self.client.post(f"/api/plugins/renovate/updates/{pending_id}/approve", cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["status"], "approved")

if __name__ == "__main__":
    unittest.main()
