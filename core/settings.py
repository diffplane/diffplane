"""Application configuration.

Lives in core/ so that plugins, scripts and tests can read configuration
without importing main.py -- which builds the FastAPI app, connects to the
database and mounts every route as a side effect of being imported.
"""

import os
from typing import Optional

from pydantic_settings import BaseSettings


def env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


class Settings(BaseSettings):
    database_url: str = os.getenv("DATABASE_URL", "sqlite:///./diffplane.db")
    # No built-in users. There used to be a default (admin/adminpass, ...), so a
    # deployment that forgot to set this -- including a Keycloak one, because /login
    # works in every mode -- accepted the documented demo passwords.
    basic_auth_users: str = os.getenv("BASIC_AUTH_USERS", "")
    receptor_address: str = os.getenv("RECEPTOR_ADDRESS", "localhost:8888")
    receptor_node_id: str = os.getenv("RECEPTOR_NODE_ID", "vericontroller")
    ansible_playbook_dir: str = os.getenv("ANSIBLE_PLAYBOOK_DIR", "/etc/ansible/playbooks")
    ansible_inventory_dir: str = os.getenv("ANSIBLE_INVENTORY_DIR", "/etc/ansible/inventory")

    auth_mode: str = os.getenv("AUTH_MODE", "basic")
    keycloak_url: str = os.getenv("KEYCLOAK_URL", "http://localhost:8080")
    keycloak_realm: str = os.getenv("KEYCLOAK_REALM", "diffplane")
    keycloak_client_id: str = os.getenv("KEYCLOAK_CLIENT_ID", "diffplane-api")
    # Empty means "derive from keycloak_url + realm"; set explicitly when the
    # issuer the tokens carry differs from the URL we reach Keycloak on (common
    # in Docker, where the browser sees localhost:8180 and the API sees keycloak:8080).
    keycloak_issuer: str = os.getenv("KEYCLOAK_ISSUER", "")
    keycloak_verify_aud: bool = env_bool("KEYCLOAK_VERIFY_AUD", True)
    # The token claim that names the user. Four-eyes compares these names, so it must
    # be one the user cannot change: preferred_username is only safe when the realm
    # does not let users edit their username (editUsernameAllowed=false). `sub` is
    # immutable but is an opaque id.
    keycloak_username_claim: str = os.getenv("KEYCLOAK_USERNAME_CLAIM", "preferred_username")
    # A confidential client with a service account allowed to read users (realm-management
    # roles view-users and view-clients). With it Diffplane finds the Keycloak user behind
    # a GitLab approval by their verified work email, and reads their current role
    # (services.user_directory). Empty: GitLab approvals only count for accounts an admin
    # linked under Settings & Compliance > GitLab Users.
    keycloak_directory_client_id: str = os.getenv("KEYCLOAK_DIRECTORY_CLIENT_ID", "")
    keycloak_directory_client_secret: str = os.getenv("KEYCLOAK_DIRECTORY_CLIENT_SECRET", "")
    # Keycloak user attributes holding a person's GitLab / GitHub username, set when the
    # account is created. A GitLab approver is matched by it first (then by email). Used
    # only while Keycloak's user profile declares the attribute and users cannot edit it:
    # otherwise anyone could claim someone else's account. Empty: not used.
    keycloak_gitlab_username_attribute: str = os.getenv("KEYCLOAK_GITLAB_USERNAME_ATTRIBUTE", "gitlab_username")
    keycloak_github_username_attribute: str = os.getenv("KEYCLOAK_GITHUB_USERNAME_ATTRIBUTE", "github_username")

    # Development stacks ship fixed keys and demo users; DIFFPLANE_ENV (core.environment)
    # decides whether they are allowed. Production allows none of them.

    # Rego policies are code that decides who may deploy. By default they are managed
    # in version control and mounted read-only; the import API is off.
    policy_import_enabled: bool = env_bool("POLICY_IMPORT_ENABLED", False)

    # Session cookie signing. SESSION_SECRET must be set and stable across
    # replicas and restarts; a generated per-process value would invalidate every
    # session on restart and break multi-replica deployments outright.
    session_secret: str = os.getenv("SESSION_SECRET", "")
    session_max_age: int = int(os.getenv("SESSION_MAX_AGE", "86400"))
    cookie_secure: bool = env_bool("COOKIE_SECURE", True)

    # Comma-separated list of exact origins permitted to make credentialed
    # cross-origin calls. "*" is rejected at startup because it is unsafe in
    # combination with cookie auth.
    cors_allow_origins: str = os.getenv("CORS_ALLOW_ORIGINS", "")

    # When False (the default) a failure to reach or parse an OPA decision blocks
    # the deployment instead of letting it through.
    opa_fail_open: bool = env_bool("OPA_FAIL_OPEN", False)
    opa_server: Optional[str] = os.getenv("OPA_SERVER")

    # Deployment execution. The poll loop previously hardcoded 300 one-second
    # iterations, so any deployment longer than five minutes was recorded as a
    # timeout even when it succeeded.
    deployment_timeout_seconds: int = int(os.getenv("DEPLOYMENT_TIMEOUT_SECONDS", "1800"))
    deployment_poll_interval_seconds: float = float(os.getenv("DEPLOYMENT_POLL_INTERVAL_SECONDS", "2"))

    # Default page size for list endpoints that would otherwise return whole tables.
    default_page_size: int = int(os.getenv("DEFAULT_PAGE_SIZE", "100"))
    max_page_size: int = int(os.getenv("MAX_PAGE_SIZE", "500"))

    log_level: str = os.getenv("LOG_LEVEL", "INFO")

    # Hardware security keys (WebAuthn). The relying party id is the host name users
    # open Diffplane at; a key registered under one id does not work under another.
    # Origins: the full URLs (scheme, host, port) the browser shows.
    webauthn_rp_id: str = os.getenv("WEBAUTHN_RP_ID", "localhost")
    webauthn_rp_name: str = os.getenv("WEBAUTHN_RP_NAME", "Diffplane")
    webauthn_origins: str = os.getenv("WEBAUTHN_ORIGINS", "http://localhost:8080")

    class Config:
        env_file = ".env"
        # .env.example (which the README has you copy to .env) also carries settings
        # other modules read with os.getenv. pydantic-settings forbids undeclared
        # keys by default, so a copied .env stopped the app at import.
        extra = "ignore"


settings = Settings()
