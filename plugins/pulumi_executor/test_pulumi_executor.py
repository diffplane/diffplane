#!/usr/bin/env python3
"""
Unit tests for Pulumi Executor integration plugin.
"""
import os
import sys
import unittest
from datetime import datetime

# Set test environment
os.environ["DATABASE_URL"] = "sqlite:///./test_pulumi.db"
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
from plugins.pulumi_executor.plugin import PulumiExecutor, PulumiExecution

class TestPulumiExecutorPlugin(unittest.TestCase):
    
    @classmethod
    def setUpClass(cls):
        cls.engine = create_engine("sqlite:///./test_pulumi.db")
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
        if os.path.exists("test_pulumi.db"):
            os.remove("test_pulumi.db")
        cls.client_context.__exit__(None, None, None)

    def test_pulumi_executor_endpoints(self):
        # 1. Register Executor
        payload = {
            "executor_id": "runner-01",
            "executor_name": "Pulumi Runner Node",
            "address": "127.0.0.1:8899",
            "executor_metadata": {"zone": "us-east-1"}
        }
        res = self.client.post("/api/plugins/pulumi_executor/executors", json=payload, cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["executor_id"], "runner-01")
        self.assertEqual(res.json()["status"], "active")
        
        # 2. List Executors
        res = self.client.get("/api/plugins/pulumi_executor/executors", cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertTrue(len(res.json()) > 0)
        
        # 3. Check Health (expect inactive because mock node is offline)
        res = self.client.get("/api/plugins/pulumi_executor/executors/runner-01/health", cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["status"], "inactive")
        
        # 4. Trigger Execution (preview)
        execute_payload = {
            "executor_id": "runner-01",
            "change_id": "change-101",
            "command": "preview",
            "stack": "staging"
        }
        res = self.client.post("/api/plugins/pulumi_executor/execute", json=execute_payload, cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["status"], "failed")  # fails connection to runner -> status failed
        
        # 5. List Executions
        res = self.client.get("/api/plugins/pulumi_executor/executions", cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertTrue(len(res.json()) > 0)
        self.assertEqual(res.json()[0]["stack"], "staging")
        
        # 6. Retrieve Execution by ID
        exec_id = res.json()[0]["execution_id"]
        res = self.client.get(f"/api/plugins/pulumi_executor/executions/{exec_id}", cookies=self.cookies)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["execution_id"], exec_id)

if __name__ == "__main__":
    unittest.main()
