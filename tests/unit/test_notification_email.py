"""Notification emails: text from merge requests cannot add markup or links."""

from notifications import EmailNotificationClient, safe_link


def test_untrusted_fields_are_escaped():
    client = EmailNotificationClient.__new__(EmailNotificationClient)
    body = client._build_html_body({
        "type": "approval_required",
        "message": "<script>alert(1)</script>",
        "change": {"title": '<a href="https://evil.example/login">Re-authenticate</a>', "author": "<b>x</b>",
                   "change_id": "CHG-1", "environment": "production", "risk_level": "high",
                   "url": "javascript:alert(1)"},
    })
    assert "<script>" not in body and "evil.example/login\">" not in body and "<b>x</b>" not in body
    assert "&lt;a href=" in body
    assert 'href="#"' in body


def test_only_http_links():
    assert safe_link("https://diffplane.example/changes/1") == "https://diffplane.example/changes/1"
    assert safe_link("javascript:alert(1)") == "#"
    assert safe_link(None) == "#"
