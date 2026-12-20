"""Diffplane application entry point.

This module composes the application and nothing else: configuration and logging,
middleware, the router table, and the startup/shutdown lifecycle. Request handling
lives in `api/`, longer-lived logic in `services/`, and everything they both depend on
in `core/`.

    core/       settings, database, models, security, policy access, compliance
    api/        routers -- one module per resource
    services/   deployment orchestration, approval counting, notifications
    plugins/    auto-discovered integrations, mounted at /api/plugins/<name>

`core` imports nothing from here, so a plugin, a script or a test can use it without
constructing the app.
"""

import asyncio
import logging
import time
import uuid
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from core.static_files import RevalidatingStaticFiles

from core import policy as core_policy
from core.db import SessionLocal, database_url, redact_dsn, verify_connection
from core.security import basic_users
from core.settings import settings

import plugins
from plugins import registry as plugin_registry

from api import api_docs, approvals, audit, changes, ci_deploy, compliance, compliance_templates, deploy_configs, deployment_records, deployments, identities, notifications, plans, policies, release_notes, security_keys, system
from services.approvals import PolicyUnavailable
from services.reconciliation import report_queue_state
from services import worker as deployment_worker
from services.notifications import init_notification_manager
from services import audit_integrity
import webhook_replay_protection

_checkpoint_stop = asyncio.Event()
_checkpoint_task = None
_webhook_cleanup_task = None

load_dotenv()

# Logging level comes from LOG_LEVEL so production deployments are not forced into
# DEBUG, which previously caused credentials to be written to stdout.
_log_level_name = settings.log_level.strip().upper()
logging.basicConfig(
    level=getattr(logging, _log_level_name, logging.INFO),
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)

verify_connection()

# Published development secrets, demo passwords or missing signing keys stop the
# process here in production; a database that has run in production refuses
# development mode (core.startup_checks, core.environment).
from core import startup_checks  # noqa: E402
startup_checks.startup()


def __getattr__(name):
    """Backwards compatibility for `from main import opa_client`.

    Plugins should call `core.policy.get_opa_client()`. This keeps any remaining
    caller working and always reflects the current client.
    """
    if name == "opa_client":
        return core_policy.get_opa_client()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


app = FastAPI(title="Diffplane", version="1.0.0")

# CORS. Credentialed cross-origin requests require an explicit allowlist: with
# allow_origins=["*"] Starlette echoes the caller's own Origin whenever the request
# carries a cookie, which would let any site read authenticated responses on behalf
# of a logged-in user.
cors_origins = [o.strip() for o in settings.cors_allow_origins.split(",") if o.strip()]
if "*" in cors_origins:
    raise RuntimeError(
        "CORS_ALLOW_ORIGINS must not contain '*' -- wildcard origins cannot be combined "
        "with cookie authentication. List the exact origins that need API access."
    )
if cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )
    logger.info(f"CORS enabled for origins: {', '.join(cors_origins)}")
else:
    # Same-origin only: the bundled UI is served by this app, so no CORS headers are
    # needed for normal operation.
    logger.info("CORS disabled (same-origin only); set CORS_ALLOW_ORIGINS to permit browser clients on other origins")


app.mount("/static", RevalidatingStaticFiles(directory="web"), name="static")


# A policy engine that is configured but gave no usable answer: nothing that depends
# on the decision goes ahead (services.approvals.required_approvers_for).
@app.exception_handler(PolicyUnavailable)
async def policy_unavailable(request: Request, exc: PolicyUnavailable):
    logger.error("Policy unavailable for %s %s: %s", request.method, request.url.path, exc)
    return JSONResponse(status_code=503, content={"detail": "The policy engine could not be consulted; "
                                                            "try again shortly."})


# Browser security headers. The UI uses inline scripts and handlers, so the policy
# does not restrict scripts yet; it stops framing (clickjacking an Approve or Deploy
# button), plugins and <base> rewrites, and forms posting elsewhere.
SECURITY_HEADERS = {
    "Content-Security-Policy": "frame-ancestors 'none'; object-src 'none'; base-uri 'self'; form-action 'self'",
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    if settings.cookie_secure:
        # Served over HTTPS (that is what COOKIE_SECURE says): browsers keep to it.
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


# Request logging. Headers are deliberately never logged: they carry the session
# cookie and bearer tokens, and logs are routinely shipped to aggregators.
@app.middleware("http")
async def log_requests(request: Request, call_next):
    # Correlation id: accept an inbound one from a proxy, otherwise mint one. Returned
    # on every response so a user-reported error can be traced to its log lines.
    request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:16]
    request.state.request_id = request_id

    start_time = time.perf_counter()
    response = await call_next(request)
    duration = (time.perf_counter() - start_time) * 1000
    response.headers["X-Request-ID"] = request_id

    logger.info(
        "%s %s -> %s (%.1fms) [%s]",
        request.method,
        request.url.path,
        response.status_code,
        duration,
        request_id,
    )
    return response


# Routers. `system` is registered first so its /api/plugins/{plugin_name}/health route
# is matched before the plugin routers mounted at startup.
app.include_router(system.router)
# Before the plugins mount theirs: /api/plugins/<name>/openapi.json and /docs.
app.include_router(api_docs.router)
app.include_router(changes.router)
app.include_router(approvals.router)
app.include_router(plans.router)
app.include_router(deployments.router)
app.include_router(deployment_records.router)
app.include_router(ci_deploy.router)
app.include_router(deploy_configs.router)
app.include_router(identities.router)
app.include_router(audit.router)
app.include_router(notifications.router)
app.include_router(policies.router)
app.include_router(security_keys.router)
app.include_router(release_notes.router)
app.include_router(compliance_templates.router)
app.include_router(compliance.router, prefix="/api/compliance")
# Compliance used to be the attestation_ledged_soc2 plugin. Keep its old paths working
# for pipelines that post evidence there, without advertising them.
app.include_router(compliance.router, prefix=compliance.LEGACY_PREFIX, include_in_schema=False)


async def _startup() -> None:
    logger.info(f"Starting Diffplane (auth_mode={settings.auth_mode}, log_level={_log_level_name})")
    logger.info(f"Database: {redact_dsn(database_url)}")
    logger.info(f"Available users: {', '.join(basic_users.keys())}")
    if not settings.cookie_secure:
        logger.warning("COOKIE_SECURE=false - session cookies will be sent over plaintext HTTP. Use only for local development.")
    if settings.opa_fail_open:
        logger.warning("OPA_FAIL_OPEN=true - deployments will proceed when policy decisions are unavailable.")

    init_notification_manager()
    core_policy.init_opa_client()

    # Deployments are a durable queue now: work left by a stopped worker keeps its
    # row and is reclaimed and resumed once its lease expires. This only reports.
    report_queue_state()
    deployment_worker.start_embedded()

    # Signed audit checkpoints, exported outside the database (services.audit_integrity).
    global _checkpoint_task
    _checkpoint_task = asyncio.create_task(audit_integrity.run_periodic_checkpoints(_checkpoint_stop))
    # Old webhook events (replay protection looks back only over its window).
    global _webhook_cleanup_task
    _webhook_cleanup_task = asyncio.create_task(webhook_replay_protection.run_periodic_cleanup(_checkpoint_stop))

    logger.info("🔌 Discovering plugins...")
    plugins.discover_plugins()

    logger.info("🔌 Initializing plugins...")
    plugins.initialize_plugins(app, SessionLocal)

    loaded_plugins = plugin_registry.list_plugins()
    if loaded_plugins:
        logger.info(f"✅ Loaded {len(loaded_plugins)} plugin(s): {', '.join(loaded_plugins)}")
    else:
        logger.info("ℹ️  No plugins loaded")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Application lifecycle.

    Replaces the deprecated @app.on_event hooks and adds the shutdown half, which
    never ran before -- BasePlugin.shutdown() was defined on every plugin and called
    by nothing.
    """
    await _startup()
    try:
        yield
    finally:
        await deployment_worker.stop_embedded()
        _checkpoint_stop.set()
        opa = core_policy.get_opa_client()
        if opa is not None and hasattr(opa, "aclose"):
            await opa.aclose()
        for plugin_name in plugin_registry.list_plugins():
            plugin = plugin_registry.get_plugin(plugin_name)
            try:
                plugin.shutdown()
            except Exception as e:
                logger.error(f"Error shutting down plugin {plugin_name}: {e}")
        logger.info("Diffplane shutdown complete")


app.router.lifespan_context = lifespan
