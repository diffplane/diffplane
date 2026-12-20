"""Settings outside Python that the review changed: the demo stack listens on
loopback only, and Mermaid is pinned by hash and renders without scripts."""

import os
import re

import yaml

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")


def _read(*path):
    with open(os.path.join(ROOT, *path), encoding="utf-8") as f:
        return f.read()


def test_compose_publishes_the_app_on_loopback_only():
    compose = yaml.safe_load(_read("docker-compose.yml"))
    for name, service in compose["services"].items():
        for port in service.get("ports", []):
            assert str(port).startswith("127.0.0.1:"), f"{name} publishes {port} on every interface"
    assert "127.0.0.1:8080:8080" in compose["services"]["app"]["ports"]


def test_mermaid_is_pinned_by_hash_and_renders_without_scripts():
    html = _read("web", "index.html")
    tags = re.findall(r"<script[^>]*mermaid[^>]*>", html, flags=re.S)
    assert len(tags) == 1
    tag = tags[0]
    assert re.search(r"mermaid@\d+\.\d+\.\d+/", tag), "a moving version cannot be pinned by hash"
    assert re.search(r'integrity="sha384-[A-Za-z0-9+/]{64}"', tag)
    assert 'crossorigin="anonymous"' in tag
    assert re.findall(r"securityLevel:\s*'([a-z]+)'", html) == ["antiscript"]
