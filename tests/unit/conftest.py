"""Test environment.

core.security refuses to import without SESSION_SECRET, and core.db builds an
engine from DATABASE_URL, so both must be set before anything under core is
imported. Setting them here (conftest is imported first) keeps the test modules
themselves free of import-order tricks.
"""

import os
import sys

os.environ.setdefault("SESSION_SECRET", "unit-test-session-secret")
os.environ.setdefault("DATABASE_URL", "postgresql://diffplane:diffplane@localhost:5432/diffplane")
os.environ.setdefault("WEBHOOK_REQUIRE_SIGNATURE", "true")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
