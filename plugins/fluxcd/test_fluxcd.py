#!/usr/bin/env python3
"""
Unit tests for FluxCD integration plugin.
"""
import os
import hmac
import hashlib
import json as _json
import sys
import unittest
from datetime import datetime

# Set test environment
os.environ["DATABASE_URL"] = "sqlite:///./test_fluxcd.db"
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
from plugins.fluxcd.plugin import FluxConnection, FluxAlert

WEBHOOK_SECRET = os.environ.setdefault("FLUX_WEBHOOK_SECRET", "test-webhook-secret")


def _signed(payload, header="X-Flux-Signature"):
    """Webhook endpoints verify signatures; an unsigned post is rejected with 401.

    Returns (body_bytes, headers) so the test signs exactly the bytes it sends.
    """
    body = _json.dumps(payload).encode()
    sig = hmac.new(WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
    return body, {header: sig, "Content-Type": "application/json"}


class TestFluxCDPlugin(unittest.TestCase):
    
    @classmethod
    def setUpClass(cls):
        cls.engine = create_engine("sqlite:///./test_fluxcd.db")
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
        if os.path.exists("test_fluxcd.db"):
            os.remove("test_fluxcd.db")
        cls.client_context.__exit__(None, None, None)

    def test_fluxcd_endpoints(self):
        # 1. Health Check
        res = self.client.get("/api/plugins/fluxcd/health")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["name"], "fluxcd")
        
        # 2. Add Connection
        payload = {
            "connection_name": "flux-production",
            "cluster_name": "gke-production-cluster",
            "api_url": "https://gke.example.com",
            "is_active": True
        }
        res = self.client.post("/api/plugins/fluxcd/connections", json=payload, cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["connection_name"], "flux-production")
        
        # 3. List Connections
        res = self.client.get("/api/plugins/fluxcd/connections", cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertTrue(len(res.json()) > 0)
        
        # 4. Ingest Alert via Webhook
        webhook_payload = {
            "cluster": "flux-production",
            "involvedObject": {
                "kind": "Kustomization",
                "name": "backend-sync",
                "namespace": "flux-system"
            },
            "severity": "info",
            "timestamp": datetime.utcnow().isoformat(),
            "message": "Update completed",
            "reason": "ReconciliationSucceeded"
        }
        res = self.client.post('/api/plugins/fluxcd/webhook', content=_signed(webhook_payload)[0], headers=_signed(webhook_payload)[1])
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["status"], "accepted")
        
        # 5. List Alerts
        res = self.client.get("/api/plugins/fluxcd/alerts", cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertTrue(len(res.json()) > 0)
        self.assertEqual(res.json()[0]["kustomization_name"], "backend-sync")
        
        # 6. List Mock Kustomizations
        res = self.client.get("/api/plugins/fluxcd/kustomizations", cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertTrue(len(res.json()) > 0)
        
        # 7. Mock Reconcile
        res = self.client.post("/api/plugins/fluxcd/kustomizations/backend-sync/reconcile", cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["status"], "success")

if __name__ == "__main__":
    unittest.main()
