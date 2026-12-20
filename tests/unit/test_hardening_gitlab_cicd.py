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


def test_artifact_download_does_not_send_the_token_to_object_storage(monkeypatch):
    """GitLab answers /jobs/:id/artifacts with a redirect to a presigned storage URL;
    the token must stay with GitLab."""
    import asyncio

    import httpx

    from plugins.gitlab_cicd import plugin as gl

    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.host, request.headers.get("private-token")))
        if request.url.host == "gitlab.example":
            return httpx.Response(302, headers={"location": "https://bucket.s3.example/a.zip?sig=x"})
        return httpx.Response(200, content=b"zip-bytes")

    real = httpx.AsyncClient
    monkeypatch.setattr(gl.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    client = gl.GitLabAPIClient("https://gitlab.example", "glpat-secret")
    assert asyncio.run(client.download("/projects/1/jobs/2/artifacts", 1024)) == b"zip-bytes"
    assert seen == [("gitlab.example", "glpat-secret"), ("bucket.s3.example", None)]
