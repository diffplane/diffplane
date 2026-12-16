#!/usr/bin/env python3
"""Check the documentation against the code.

Documentation drifts silently. This turns the checkable subset of that drift into a
test that fails, so a doc claiming an endpoint or column that does not exist is caught
the same way a broken import is.

What it checks:

  1. Endpoint references in prose        (`GET /api/...`)
  2. Routes declared in code blocks      (`@app.get("/api/...")`)
  2b. API URLs inside curl commands      (`curl ... http://host/api/...`)
  3. Internal markdown links resolve
  4. Table names in ```sql blocks exist
  5. Symbols imported in ```python blocks exist
  6. Known-stale strings are absent

What it cannot check: whether the prose is *true*. A sentence describing behaviour
that changed will pass every check here. Treat this as a floor, not a guarantee.

Usage:
    python scripts/verify_docs.py                  # uses a running app for routes
    python scripts/verify_docs.py --no-runtime     # skip route checks (no app needed)

Routes come from the live app's OpenAPI schema, so run it against a started stack.
"""

import ast
import glob
import json
import os
import re
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE_URL = os.getenv("VERIFY_DOCS_URL", "http://localhost:8080")

# Placeholder names that legitimately appear in templates and guides.
PLACEHOLDER_TABLES = {"your_table", "my_resources"}
# Marker a doc uses to say "this is a sketch, not the current API".
ILLUSTRATIVE = ("Illustrative", "NOT IMPLEMENTED")
# "/home/" catches absolute paths from a developer machine leaking into the docs.
STALE_STRINGS = ["Delta Inspector", "keycloak-config", "/home/", "go.mod", "main.go"]


def docs(include_superseded=False):
    out = [d for d in glob.glob("**/*.md", recursive=True) if "node_modules" not in d]
    if not include_superseded:
        out = [d for d in out if "superseded" not in d]
    return sorted(out)


def norm_route(p):
    """Collapse path parameters so docs and the route table compare equal.

    Docs use concrete values (`/pipelines/42/approve`) and shell placeholders
    (`/pipelines/PIPELINE_ID/approve`) where the route table has `{pipeline_db_id}`.
    Numeric segments, ALL_CAPS placeholders and $VARS all normalise to `{}`.
    """
    p = re.sub(r"\{[^}]+\}", "{}", p.rstrip("/"))
    p = re.sub(r"\$\{?[A-Za-z_][A-Za-z0-9_]*\}?", "{}", p)
    segments = []
    for seg in p.split("/"):
        # Instance identifiers: digits, ALL_CAPS placeholders, or slugs carrying a
        # digit or hyphen (receptor-node-01, chg-001).
        if (seg.isdigit()
                or re.fullmatch(r"[A-Z][A-Z0-9_]{2,}", seg)
                or re.fullmatch(r"[a-z][a-z0-9]*([-_][a-z0-9]+)+", seg)):
            seg = "{}"
        segments.append(seg)
    return "/".join(segments) or "/"


def matches_route(candidate, routes):
    """True when a documented path matches a real route.

    Handles `{name:path}` converters, which swallow slashes -- for example
    /backends/{id}/secrets/{secret_path:path}/exists matches
    /backends/1/secrets/secret/data/db/password/exists.
    """
    norm = norm_route(candidate)
    if norm in routes:
        return True
    for r in routes:
        pattern = "^" + re.escape(r).replace(r"\{\}", "[^/]+") + "$"
        if re.match(pattern, norm):
            return True
        # A trailing/interior {} may stand for a path converter.
        greedy = "^" + re.escape(r).replace(r"\{\}", ".+") + "$"
        if re.match(greedy, norm):
            return True
    return False


def fetch_routes():
    with urllib.request.urlopen(f"{BASE_URL}/openapi.json", timeout=10) as r:
        return {norm_route(p) for p in json.load(r)["paths"]}


def real_tables():
    """Table names the schema defines, without needing a database.

    Alembic is the source of truth (`op.create_table` in alembic/versions/). The
    archived SQL under migrations/legacy/ is still read so that documentation
    referring to tables which predate the Alembic baseline -- or which exist but have
    no ORM model, like repository_configs -- does not report as wrong.
    """
    tables = {"schema_migrations", "alembic_version"}

    # Plugins with a database of their own keep their migrations with the plugin
    # (plugins/ansible_facts/migrations).
    for path in glob.glob("alembic/versions/*.py") + glob.glob("plugins/*/migrations/versions/*.py"):
        src = open(path, encoding="utf-8").read()
        tables |= set(re.findall(r"op\.create_table\(\s*['\"]([a-z0-9_]+)['\"]", src, re.I))
        # Views can be queried like tables. Read both spellings: a literal
        # CREATE VIEW, and a VIEWS = [("name", """sql"""), ...] list a migration
        # loops over (plugins/tfstate_backend).
        tables |= set(re.findall(r"CREATE\s+(?:OR\s+REPLACE\s+)?VIEW\s+([a-z_][a-z0-9_]*)", src, re.I))
        listed = re.search(r"^VIEWS\s*=\s*\[(.*?)^\]", src, re.S | re.M)
        if listed:
            tables |= set(re.findall(r"^\s*\(\s*['\"]([a-z0-9_]+)['\"]\s*,", listed.group(1), re.M))

    for path in glob.glob("migrations/legacy/*.sql") + glob.glob("migrations/legacy/plugins/*.sql"):
        tables |= set(re.findall(
            r"CREATE TABLE(?:\s+IF NOT EXISTS)?\s+([a-z_][a-z0-9_]*)",
            open(path, encoding="utf-8").read(), re.I))

    return {t.lower() for t in tables}


def module_symbols():
    mods = {}
    for p in (glob.glob("*.py") + glob.glob("core/*.py")
              + glob.glob("plugins/*/plugin.py") + ["plugins/base.py"]):
        mod = p[:-3].replace("/", ".")
        try:
            tree = ast.parse(open(p, encoding="utf-8").read())
        except (SyntaxError, FileNotFoundError):
            continue
        names = set()
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(node.name)
            elif isinstance(node, ast.Assign):
                names |= {t.id for t in node.targets if isinstance(t, ast.Name)}
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                names.add(node.target.id)
        mods[mod] = names
    if os.path.exists("core/__init__.py"):
        mods["core"] = set(re.findall(r'"([A-Za-z_]+)"', open("core/__init__.py").read()))
    return mods


def main():
    os.chdir(ROOT)
    runtime = "--no-runtime" not in sys.argv
    failures = []

    def check(name, bad):
        status = "PASS" if not bad else "FAIL"
        print(f"  [{status}] {name}: {len(bad)}")
        for b in bad:
            print(f"           {b}")
        failures.extend(bad)

    routes = set()
    if runtime:
        try:
            routes = fetch_routes()
        except Exception as e:
            print(f"  [SKIP] could not reach {BASE_URL} ({e}); run with --no-runtime to silence")
            runtime = False

    # 1 + 2: endpoints
    if runtime:
        bad = []
        prose = re.compile(r"`?(?:GET|POST|PUT|DELETE|PATCH)\s+(/api/[A-Za-z0-9_/{}\-\.]+)")
        for d in docs():
            for m in prose.finditer(open(d, encoding="utf-8").read()):
                r = m.group(1).rstrip("`").rstrip(".,")
                if norm_route(r) in routes:
                    continue
                if re.match(r"/api/plugins/[a-z_]+/health$", r):  # generic plugin health route
                    continue
                bad.append(f"{d}: {r}")
        check("endpoint references in prose", bad)

        bad = []
        decl = re.compile(r'@(?:app|self\.router|router)\.(get|post|put|delete|patch)\(\s*["\']([^"\']+)["\']')
        for d in docs():
            for block in re.findall(r"```python\n(.*?)```", open(d, encoding="utf-8").read(), re.S):
                for verb, route in decl.findall(block):
                    if not route.startswith("/api"):
                        continue
                    n = norm_route(route)
                    if n in routes or any(x.endswith(n) for x in routes):
                        continue
                    idx = block.find(route)
                    if any(k in block[max(0, idx - 260):idx] for k in ILLUSTRATIVE):
                        continue
                    bad.append(f"{d}: {verb.upper()} {route}")
        check("routes declared in code blocks", bad)

        # URLs inside curl commands. The prose check above only matches a verb
        # directly followed by a path, so `curl -X POST http://host/api/...` slipped
        # through -- which is how a whole guide came to document /api/receptor/nodes
        # when the real route is /api/plugins/ansible_receptor/nodes.
        bad = []
        # Only URLs pointing at Diffplane itself; guides also curl GitLab, Vault and
        # ArgoCD, whose APIs are not ours to validate.
        OWN_HOST = re.compile(r"localhost:8080|127\.0\.0\.1:8080|diffplane[^/\s]*")
        curl_url = re.compile(r'curl[^\n|]*?https?://([^/\s]+)(/api/[A-Za-z0-9_/{}$\-\.]+)')
        for d in docs():
            for m in curl_url.finditer(open(d, encoding="utf-8").read()):
                if not OWN_HOST.search(m.group(1)):
                    continue
                r = m.group(2).rstrip('"\'`').rstrip(".,")
                if matches_route(r, routes):
                    continue
                if re.match(r"/api/plugins/[a-z_]+/health$", r):
                    continue
                if "my_plugin" in r:            # template placeholder in the guide
                    continue
                bad.append(f"{d}: {r}")
        check("API URLs in curl commands", bad)

    # 3: links
    bad = []
    for d in docs(include_superseded=True):
        base = os.path.dirname(d)
        for _, target in re.findall(r"\[([^\]]+)\]\(([^)#]+?)(?:#[^)]*)?\)",
                                    open(d, encoding="utf-8").read()):
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            if not os.path.exists(os.path.normpath(os.path.join(base, target))):
                bad.append(f"{d}: {target}")
    check("internal links", bad)

    # 4: SQL tables
    tables = real_tables()
    bad = []
    for d in docs():
        for block in re.findall(r"```sql\n(.*?)```", open(d, encoding="utf-8").read(), re.S | re.I):
            # GRANT/REVOKE use FROM and TO for *roles*, not tables. Strip those
            # statements before looking for table references.
            block = re.sub(r"\b(?:GRANT|REVOKE)\b.*?(?:;|$)", "", block, flags=re.I | re.S | re.M)
            for t in re.findall(r"\b(?:FROM|JOIN|INTO|UPDATE|ALTER TABLE)\s+([a-z_][a-z0-9_]*)",
                                block, re.I):
                if t.lower() not in tables and t.lower() not in PLACEHOLDER_TABLES:
                    bad.append(f"{d}: table {t}")
    check("SQL table references", bad)

    # 5: python symbols
    mods = module_symbols()
    bad = []
    for d in docs():
        for block in re.findall(r"```python\n(.*?)```", open(d, encoding="utf-8").read(), re.S):
            for m in re.finditer(r"^from\s+([a-z_][a-z_0-9\.]*)\s+import\s+([^\n#]+)", block, re.M):
                mod, names = m.group(1), m.group(2)
                if mod not in mods:
                    continue
                for nm in (x.strip().split(" as ")[0].strip() for x in names.split(",")):
                    if nm and not nm.startswith("(") and nm not in mods[mod]:
                        bad.append(f"{d}: {mod}.{nm}")
    check("symbols in python snippets", bad)

    # 6: stale strings
    bad = []
    for d in docs():
        txt = open(d, encoding="utf-8").read()
        for s in STALE_STRINGS:
            if s in txt:
                bad.append(f"{d}: '{s}'")
    check("stale strings", bad)

    print()
    if failures:
        print(f"  {len(failures)} documentation issue(s)")
        return 1
    print(f"  all checks pass across {len(docs(include_superseded=True))} markdown files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
