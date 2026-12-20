"""webhook and secret-backend credentials at rest

webhook_events.headers held every request header, and GitLab sends its webhook
secret itself in X-Gitlab-Token: the stored headers are cleared (new events keep
only the event, delivery and sender headers, webhook_replay_protection.STORED_HEADERS).
The connections' webhook_secret columns are now EncryptedString; existing values
are encrypted here when ENCRYPTION_KEY is set (without it they stay readable as
they are, and are encrypted when next written). So are secret_backends.config
documents (core.crypto.EncryptedJSON).

Revision ID: 0028_webhook_secrets_at_rest
Revises: 0027_governed_runners
Create Date: 2026-12-20 12:00:00.000000
"""
from alembic import op
import sqlalchemy as sa

revision = '0028_webhook_secrets_at_rest'
down_revision = '0027_governed_runners'
branch_labels = None
depends_on = None

TABLES = ("gitlab_connections", "github_connections", "renovate_connections")


def upgrade() -> None:
    from core.crypto import ENC_PREFIX, encrypt_value

    bind = op.get_bind()
    bind.execute(sa.text("UPDATE webhook_events SET headers = NULL WHERE headers IS NOT NULL"))
    for table in TABLES:
        rows = bind.execute(sa.text(
            f"SELECT id, webhook_secret FROM {table} WHERE webhook_secret IS NOT NULL AND webhook_secret <> ''"
        )).fetchall()
        for row_id, secret in rows:
            if secret.startswith(ENC_PREFIX):
                continue
            encrypted = encrypt_value(secret)
            if encrypted != secret:
                bind.execute(sa.text(f"UPDATE {table} SET webhook_secret = :s WHERE id = :id"),
                             {"s": encrypted, "id": row_id})

    # Secret backend configs (Vault tokens, cloud keys): core.crypto.EncryptedJSON.
    import json
    key = ENC_PREFIX.rstrip(":")
    for row_id, config in bind.execute(sa.text("SELECT id, config FROM secret_backends")).fetchall():
        if not isinstance(config, dict) or set(config) == {key}:
            continue
        token = encrypt_value(json.dumps(config, sort_keys=True))
        if token and token.startswith(ENC_PREFIX):
            bind.execute(sa.text("UPDATE secret_backends SET config = CAST(:c AS JSONB) WHERE id = :id"),
                         {"c": json.dumps({key: token}), "id": row_id})


def downgrade() -> None:
    # Encrypted values stay readable by EncryptedString, and cleared headers are not
    # restored: nothing to undo.
    pass
