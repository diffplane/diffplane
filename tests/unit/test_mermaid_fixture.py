"""tests/fixtures/mermaid/facts_change_graph.mmd is what the facts plugin draws for the
input below; tests/mermaid_rendering.spec.ts renders it in a browser. If the drawing
changes, regenerate the fixture with the snippet in tests/fixtures/README.md."""

import os

from plugins.ansible_facts import mermaid

FIXTURE = os.path.join(os.path.dirname(__file__), "..", "fixtures", "mermaid", "facts_change_graph.mmd")

ROWS = [{"host": "web1", "path": "packages.nginx", "before": "1.24", "after": "1.26", "status": "changed"},
        {"host": "web2", "path": "services.<script>window.PWNED=1</script>", "before": None, "after": "on",
         "status": "added"},
        {"host": "db1", "path": "kernel", "before": "6.1", "after": "6.8", "status": "uncertain"}]
HOSTS = {"web1": ["web"], "web2": ["web"], "db1": ["db"]}


def drawing() -> str:
    return mermaid.change_graph("prod facts", "production", ROWS, HOSTS, ["note"]) + "\n"


def test_fixture_is_what_the_plugin_draws():
    with open(FIXTURE, encoding="utf-8") as f:
        assert f.read() == drawing()
