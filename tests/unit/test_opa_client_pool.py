"""One OPA connection pool per event loop, not a new client (and handshake) per
decision; closed at shutdown."""

import asyncio

import httpx

import opa_client as opa_module
from opa_client import OPAClient


def _counting_clients(monkeypatch):
    made = []
    real = httpx.AsyncClient

    def factory(**kw):
        client = real(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"result": {"allow": True}})), **kw)
        made.append(client)
        return client

    monkeypatch.setattr(opa_module.httpx, "AsyncClient", factory)
    return made


def test_decisions_share_one_client(monkeypatch):
    made = _counting_clients(monkeypatch)
    opa = OPAClient("http://opa:8181")

    async def three():
        for _ in range(3):
            assert await opa.evaluate_policy("diffplane/approval", {"x": 1}) == {"allow": True}
        await opa.aclose()

    asyncio.run(three())
    assert len(made) == 1 and made[0].is_closed


def test_a_new_loop_gets_its_own_client(monkeypatch):
    made = _counting_clients(monkeypatch)
    opa = OPAClient("http://opa:8181")
    for _ in range(2):
        asyncio.run(opa.evaluate_policy("diffplane/approval", {}))
    assert len(made) == 2


def test_a_closed_client_is_replaced(monkeypatch):
    made = _counting_clients(monkeypatch)
    opa = OPAClient("http://opa:8181")

    async def run():
        await opa.evaluate_policy("p", {})
        await opa.aclose()
        await opa.evaluate_policy("p", {})
        await opa.aclose()

    asyncio.run(run())
    assert len(made) == 2


def test_the_token_is_sent(monkeypatch):
    seen = []
    real = httpx.AsyncClient

    def factory(**kw):
        return real(transport=httpx.MockTransport(
            lambda r: seen.append(r.headers.get("authorization")) or httpx.Response(200, json={"result": {}})), **kw)

    monkeypatch.setattr(opa_module.httpx, "AsyncClient", factory)
    monkeypatch.setenv("OPA_TOKEN", "t0k")
    asyncio.run(OPAClient("http://opa:8181").evaluate_policy("p", {}))
    assert seen == ["Bearer t0k"]
