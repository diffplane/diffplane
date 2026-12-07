"""GitLab API calls verify TLS by default (GITLAB_VERIFY_TLS / GITLAB_CA_BUNDLE)."""


def test_gitlab_tls_verification(monkeypatch):
    from plugins.gitlab_cicd.plugin import gitlab_tls_verify
    monkeypatch.delenv("GITLAB_VERIFY_TLS", raising=False)
    monkeypatch.delenv("GITLAB_CA_BUNDLE", raising=False)
    assert gitlab_tls_verify() is True
    monkeypatch.setenv("GITLAB_CA_BUNDLE", "/ca.pem")
    assert gitlab_tls_verify() == "/ca.pem"
    monkeypatch.setenv("GITLAB_VERIFY_TLS", "false")
    assert gitlab_tls_verify() is False
