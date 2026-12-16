"""AWS Secrets Manager backend, against moto's in-process emulation."""

import pytest
from moto import mock_aws

from plugins.secrets_manager.clients import AWSSecretsManagerClient, SecretManagerFactory
from plugins.secrets_manager.discovery import SecretDiscoveryEngine

REGION = "eu-west-1"


@pytest.fixture
def client(monkeypatch):
    for var in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(var, "testing")
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
    with mock_aws():
        yield SecretManagerFactory.create_client("aws", {"region": REGION})


def _value(client, name):
    return client.client.get_secret_value(SecretId=name)["SecretString"]


@pytest.mark.asyncio
async def test_rotate_writes_a_new_version_without_returning_it(client):
    client.client.create_secret(Name="myapp/db-password", SecretString="old")

    result = await client.rotate_secret("myapp/db-password", "new-value")

    assert result["success"] and result["version_id"]
    assert "new-value" not in str(result)
    assert _value(client, "myapp/db-password") == "new-value"


@pytest.mark.asyncio
async def test_rotate_generates_a_value_when_none_given(client):
    client.client.create_secret(Name="myapp/api-key", SecretString="old")
    await client.rotate_secret("myapp/api-key")
    assert _value(client, "myapp/api-key") != "old"


@pytest.mark.asyncio
async def test_rotate_refuses_to_create_a_missing_secret(client):
    with pytest.raises(LookupError):
        await client.rotate_secret("does/not-exist", "x")
    assert not await client.secret_exists("does/not-exist")


@pytest.mark.asyncio
async def test_rotate_accepts_a_full_arn(client):
    arn = client.client.create_secret(Name="myapp/token", SecretString="old")["ARN"]
    await client.rotate_secret(arn, "new")
    assert _value(client, "myapp/token") == "new"


@pytest.mark.asyncio
async def test_list_filters_by_prefix(client):
    for name in ("myapp/a", "myapp/b", "other/c"):
        client.client.create_secret(Name=name, SecretString="v")
    assert sorted(await client.list_secrets("myapp/")) == ["myapp/a", "myapp/b"]
    assert len(await client.list_secrets()) == 3


@pytest.mark.asyncio
async def test_delete_keeps_the_recovery_window(client):
    client.client.create_secret(Name="myapp/old", SecretString="v")

    assert await client.delete_secret("myapp/old")

    described = client.client.describe_secret(SecretId="myapp/old")
    assert "DeletedDate" in described
    client.client.restore_secret(SecretId="myapp/old")


@pytest.mark.asyncio
async def test_delete_of_missing_secret_reports_false(client):
    assert not await client.delete_secret("never/existed")


def test_recovery_window_is_bounded():
    with pytest.raises(ValueError):
        AWSSecretsManagerClient(region=REGION, recovery_window_days=1)


def test_endpoint_url_reaches_the_boto_client(monkeypatch):
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
    c = SecretManagerFactory.create_client(
        "aws", {"region": REGION, "endpoint_url": "http://localstack:4566"}
    )
    assert c.client.meta.endpoint_url == "http://localstack:4566"


def test_discovered_arn_is_kept_whole():
    arn = "arn:aws:secretsmanager:eu-west-1:123456789012:secret:production/db-AbC123"
    engine = SecretDiscoveryEngine()

    from_text = engine.discover_from_yaml(f"env:\n  DB: {arn}\n")
    from_key = engine.discover_from_yaml(f"secretName: {arn}\n")

    assert {s.secret_path for s in from_text if s.secret_type == "aws"} == {arn}
    assert {s.secret_path for s in from_key if s.secret_type == "aws"} == {arn}
