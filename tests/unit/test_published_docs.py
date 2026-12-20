"""The pages diffplane.dev publishes (diffplane/website, build.py INCLUDE) show code
blocks as they are and do not run Mermaid, so their diagrams are text. Mermaid stays
in README.md, which only GitHub renders."""

import glob
import os

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")

# diffplane/website build.py: INCLUDE, less EXCLUDE (docs/history/**).
PUBLISHED = ["docs/*.md", "plugins/*/README.md", "examples/*.md", "examples/*/README.md",
             "deploy/helm/*/README.md", "SECURITY.md", "CONTRIBUTING.md"]


def published_files():
    for pattern in PUBLISHED:
        for path in glob.glob(os.path.join(ROOT, pattern)):
            yield os.path.relpath(path, ROOT)


def test_published_pages_have_no_mermaid():
    files = sorted(set(published_files()))
    assert "docs/TOFU_COST_ESTIMATION.md" in files and "examples/terraform/README.md" in files
    with_mermaid = [f for f in files if "```mermaid" in open(os.path.join(ROOT, f), encoding="utf-8").read()]
    assert with_mermaid == [], f"draw these diagrams as text in a code block: {with_mermaid}"
