#!/usr/bin/env python3
"""
Test script for verifying new FluxCD, Pulumi Executor, and Renovate plugins.
Uses FastAPI TestClient and SQLite to run standalone integration tests.
"""
import os
import sys
import json
import unittest
from datetime import datetime

# Set test environment variables before imports
os.environ["DATABASE_URL"] = "sqlite:///./test_plugins.db"
os.environ["AUTH_MODE"] = "basic"

# Add parent directory to path so we can import modules
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Import custom compilers for SQLite compatibility with PostgreSQL types
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.dialects.postgresql import JSONB, ARRAY

@compiles(JSONB, "sqlite")
def compile_jsonb_sqlite(type_, compiler, **kw):
    return "JSON"

@compiles(ARRAY, "sqlite")
def compile_array_sqlite(type_, compiler, **kw):
    return "TEXT"

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

# Import FastAPI app and Base
from main import app
from core import Base as MainBase, get_db
import audit_log
import webhook_replay_protection

# Import Plugins to register their database models and router endpoints
from plugins.fluxcd.plugin import FluxConnection, FluxAlert
from plugins.pulumi_executor.plugin import PulumiExecutor, PulumiExecution
from plugins.renovate.plugin import RenovateConnection, RenovateUpdate

class TestNewPlugins(unittest.TestCase):
    
    @classmethod
    def setUpClass(cls):
        # Create test engine and tables
        cls.engine = create_engine("sqlite:///./test_plugins.db")
        cls.SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=cls.engine)
        
        # Clean up database if left over
        MainBase.metadata.drop_all(bind=cls.engine)
        audit_log.Base.metadata.drop_all(bind=cls.engine)
        webhook_replay_protection.Base.metadata.drop_all(bind=cls.engine)
        
        # One Base covers every table now (core.db.Base); this used to need
        # three separate create_all calls, one per declarative_base().
        MainBase.metadata.create_all(bind=cls.engine)
        
        cls.client_context = TestClient(app)
        cls.client = cls.client_context.__enter__()
        
        # Helper to get authenticated cookies for test client
        # By default, login returns cookies. In basic auth mode, we post to /login
        login_data = {
            "username": "admin",
            "password": "adminpass"
        }
        response = cls.client.post("/login", data=login_data)
        assert response.status_code == 200, f"Login failed: {response.text}"
        cls.cookies = response.cookies

    @classmethod
    def tearDownClass(cls):
        # Clean up database
        MainBase.metadata.drop_all(bind=cls.engine)
        audit_log.Base.metadata.drop_all(bind=cls.engine)
        webhook_replay_protection.Base.metadata.drop_all(bind=cls.engine)
        if os.path.exists("test_plugins.db"):
            os.remove("test_plugins.db")
        cls.client_context.__exit__(None, None, None)

    def test_01_fluxcd_plugin(self):
        print("\n🧪 Testing FluxCD Plugin...")
        
        # 1. Health check
        res = self.client.get("/api/plugins/fluxcd/health")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["name"], "fluxcd")
        
        # 2. Register a connection
        conn_payload = {
            "connection_name": "production-cluster",
            "cluster_name": "kubernetes-production",
            "api_url": "https://k8s.production.example.com",
            "is_active": True
        }
        res = self.client.post("/api/plugins/fluxcd/connections", json=conn_payload, cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["connection_name"], "production-cluster")
        
        # 3. List connections
        res = self.client.get("/api/plugins/fluxcd/connections", cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertTrue(len(res.json()) >= 1)
        
        # 4. Ingest an alert via webhook
        alert_payload = {
            "cluster": "production-cluster",
            "involvedObject": {
                "kind": "Kustomization",
                "name": "frontend-sync",
                "namespace": "flux-system"
            },
            "severity": "info",
            "timestamp": datetime.utcnow().isoformat(),
            "message": "Reconciliation completed successfully",
            "reason": "ReconciliationSucceeded"
        }
        res = self.client.post("/api/plugins/fluxcd/webhook", json=alert_payload)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["status"], "accepted")
        
        # 5. List alerts
        res = self.client.get("/api/plugins/fluxcd/alerts", cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertTrue(len(res.json()) >= 1)
        self.assertEqual(res.json()[0]["kustomization_name"], "frontend-sync")
        self.assertEqual(res.json()[0]["status"], "Ready")
        
        # 6. List mock Kustomizations
        res = self.client.get("/api/plugins/fluxcd/kustomizations", cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertTrue(len(res.json()) >= 2)
        
        # 7. Reconcile Kustomization
        res = self.client.post("/api/plugins/fluxcd/kustomizations/frontend-sync/reconcile", cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["status"], "success")

    def test_02_pulumi_executor_plugin(self):
        print("\n🧪 Testing Pulumi Executor Plugin...")
        
        # 1. Register executor
        exec_payload = {
            "executor_id": "pulumi-node-1",
            "executor_name": "Pulumi Production Runner",
            "address": "localhost:8889",
            "executor_metadata": {"env": "production"}
        }
        res = self.client.post("/api/plugins/pulumi_executor/executors", json=exec_payload, cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["executor_id"], "pulumi-node-1")
        self.assertEqual(res.json()["status"], "active")
        
        # 2. List executors
        res = self.client.get("/api/plugins/pulumi_executor/executors", cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertTrue(len(res.json()) >= 1)
        
        # 3. Check executor health (expects mock offline since localhost:8889 is not running)
        res = self.client.get("/api/plugins/pulumi_executor/executors/pulumi-node-1/health", cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["status"], "inactive")  # health check connection failure -> inactive
        
        # 4. Trigger Pulumi execution (will record execution entry and fail connection gracefully)
        run_payload = {
            "executor_id": "pulumi-node-1",
            "change_id": "change-001",
            "command": "preview",
            "stack": "production"
        }
        res = self.client.post("/api/plugins/pulumi_executor/execute", json=run_payload, cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["status"], "failed")  # connection error -> status failed
        self.assertTrue("Connection error" in res.json()["output"])
        
        # 5. List executions
        res = self.client.get("/api/plugins/pulumi_executor/executions", cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertTrue(len(res.json()) >= 1)
        self.assertEqual(res.json()[0]["command"], "preview")
        self.assertEqual(res.json()[0]["stack"], "production")
        
        # 6. Fetch execution by ID
        exec_id = res.json()[0]["execution_id"]
        res = self.client.get(f"/api/plugins/pulumi_executor/executions/{exec_id}", cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["execution_id"], exec_id)

    def test_03_renovate_plugin(self):
        print("\n🧪 Testing Renovate Plugin...")
        
        # 1. Health check
        res = self.client.get("/api/plugins/renovate/health")
        self.assertEqual(res.status_code, 200)
        
        # 2. Register connection
        conn_payload = {
            "connection_name": "renovate-github",
            "repository": "diffplane/diffplane",
            "webhook_secret": "my-secret-key"
        }
        res = self.client.post("/api/plugins/renovate/connections", json=conn_payload, cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["connection_name"], "renovate-github")
        
        # 3. List connections
        res = self.client.get("/api/plugins/renovate/connections", cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertTrue(len(res.json()) >= 1)
        
        # 4. Ingest patch update (auto-approved by default fallback policy)
        patch_payload = {
            "connectionName": "renovate-github",
            "repository": "diffplane/diffplane",
            "dependency": "fastapi",
            "oldVersion": "0.104.1",
            "newVersion": "0.104.2",
            "updateType": "patch",
            "prNumber": 12
        }
        res = self.client.post("/api/plugins/renovate/webhook", json=patch_payload)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["status"], "approved")
        
        # 5. Ingest minor update (pending by default fallback policy)
        minor_payload = {
            "connectionName": "renovate-github",
            "repository": "diffplane/diffplane",
            "dependency": "fastapi",
            "oldVersion": "0.104.1",
            "newVersion": "0.105.0",
            "updateType": "minor",
            "prNumber": 13
        }
        res = self.client.post("/api/plugins/renovate/webhook", json=minor_payload)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["status"], "pending")
        
        # 6. List updates
        res = self.client.get("/api/plugins/renovate/updates", cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertTrue(len(res.json()) >= 2)
        
        # 7. Manually approve minor update
        update_id = None
        for update in res.json():
            if update["status"] == "pending":
                update_id = update["id"]
                break
        self.assertIsNotNone(update_id)
        
        res = self.client.post(f"/api/plugins/renovate/updates/{update_id}/approve", cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["status"], "approved")

if __name__ == "__main__":
    unittest.main()
