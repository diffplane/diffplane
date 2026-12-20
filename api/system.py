"""Session endpoints, health probes, plugin registry and the served UI."""

import asyncio
import html
import logging
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Cookie, Depends, Form, HTTPException, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import text

from api.deps import get_audit_logger
from audit_log import AuditAction, AuditLogger
from core import policy as core_policy
from core.db import engine
from core.security import (
    AUTH_COOKIE_NAME,
    authenticate_basic_user,
    create_auth_cookie,
    get_current_user_from_cookie,
    require_auth,
    require_role,
    verify_auth_cookie,
)
from core.settings import settings
import plugins
from plugins import registry as plugin_registry

logger = logging.getLogger(__name__)
router = APIRouter(tags=["system"])


# Simple in-process rate limit for authentication. Credential stuffing against
# /login was previously unbounded. This is per-instance, not distributed -- a
# shared store belongs with the durable worker work -- but it removes the
# trivially-automated case.
_login_attempts: Dict[str, List[float]] = {}
LOGIN_RATE_LIMIT = int(os.getenv("LOGIN_RATE_LIMIT", "10"))
LOGIN_RATE_WINDOW_SECONDS = int(os.getenv("LOGIN_RATE_WINDOW_SECONDS", "60"))


def check_login_rate_limit(client_ip: str) -> bool:
    """True when the caller may attempt a login."""
    now = time.monotonic()
    cutoff = now - LOGIN_RATE_WINDOW_SECONDS
    attempts = [t for t in _login_attempts.get(client_ip, []) if t > cutoff]

    # Bound memory: drop entries for addresses that have gone quiet.
    if len(_login_attempts) > 10_000:
        for ip in [k for k, v in _login_attempts.items() if not any(t > cutoff for t in v)]:
            _login_attempts.pop(ip, None)

    if len(attempts) >= LOGIN_RATE_LIMIT:
        _login_attempts[client_ip] = attempts
        return False

    attempts.append(now)
    _login_attempts[client_ip] = attempts
    return True


@router.post("/login")
async def login(
    request: Request,
    response: Response,
    username: str = Form(...),
    password: str = Form(...),
    audit: AuditLogger = Depends(get_audit_logger)
):
    """Handle login form submission"""
    # Local accounts are not used in pure Keycloak mode; accepting them there would
    # leave a second, unmanaged way in.
    if settings.auth_mode == "keycloak":
        raise HTTPException(status_code=404, detail="Local login is disabled (AUTH_MODE=keycloak)")
    client_ip = request.client.host if request.client else "unknown"
    if not check_login_rate_limit(client_ip):
        audit.log_failure(
            actor=username or "unknown",
            action=AuditAction.LOGIN_FAILED,
            error="Rate limit exceeded",
            remote_ip=client_ip,
            user_agent=request.headers.get("user-agent"),
        )
        logger.warning("Login rate limit exceeded for %s", client_ip)
        raise HTTPException(status_code=429, detail="Too many login attempts. Try again shortly.")

    # scrypt (~16 MB, tens of ms): off the event loop.
    user = await run_in_threadpool(authenticate_basic_user, username, password)
    if not user:
        # Log failed login attempt
        audit.log_failure(
            actor=username or "unknown",
            action=AuditAction.LOGIN_FAILED,
            error="Invalid credentials",
            remote_ip=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent")
        )
        return RedirectResponse(url="/?error=invalid", status_code=303)

    # Set auth cookie
    cookie_value = create_auth_cookie(user.username, user.role)
    response = RedirectResponse(url="/", status_code=303)
    response.set_cookie(
        key=AUTH_COOKIE_NAME,
        value=cookie_value,
        httponly=True,
        secure=settings.cookie_secure,
        max_age=settings.session_max_age,
        samesite="lax"
    )
    
    # Log successful login
    audit.log_success(
        actor=username,
        action=AuditAction.LOGIN_SUCCESS,
        actor_role=user.role,
        details={"method": "cookie_auth"},
        remote_ip=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent")
    )
    
    return response

@router.get("/logout")
async def logout(
    request: Request,
    response: Response,
    user: Optional[Dict] = Depends(get_current_user_from_cookie),
    audit: AuditLogger = Depends(get_audit_logger)
):
    """Handle logout"""
    if user:
        # Log logout
        audit.log_success(
            actor=user.get("username", "unknown"),
            action=AuditAction.LOGOUT,
            actor_role=user.get("role"),
            remote_ip=request.client.host if request.client else None
        )
    
    response = RedirectResponse(url="/", status_code=303)
    # Attributes must match those used when setting the cookie or browsers will
    # keep the original.
    response.delete_cookie(
        AUTH_COOKIE_NAME,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
    )
    return response

@router.get("/api/health")
async def health():
    """Liveness: the process is up and serving. Deliberately cheap. Also says which
    kind of installation this is, so a non-production one is never mistaken for
    production (the UI shows a banner)."""
    from core import environment
    return {"status": "ok", "environment": environment.current()}

@router.get("/api/health/ready")
async def readiness(response: Response):
    """Readiness: can this instance actually serve requests?

    The previous single health endpoint returned a static {"status": "ok"} that
    never touched the database, so an orchestrator would keep routing traffic to
    a pod whose database had gone away. Dependencies are reported individually;
    only the database is required to be ready, since the policy engine and
    notification channels are optional deployments.
    """
    checks: Dict[str, Any] = {}

    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        checks["database"] = {"status": "ok"}
    except Exception as e:
        checks["database"] = {"status": "error", "detail": str(e)[:200]}

    opa = core_policy.get_opa_client()
    if opa:
        try:
            result = await opa.health_check()
            checks["opa"] = {"status": "ok" if result.get("healthy") else "error"}
        except Exception as e:
            checks["opa"] = {"status": "error", "detail": str(e)[:200]}
    else:
        checks["opa"] = {"status": "not_configured"}

    loaded = plugin_registry.list_plugins()
    checks["plugins"] = {
        "status": "error" if plugins.discovery_failures else "ok",
        "loaded": len(loaded),
        "failed": list(plugins.discovery_failures),
    }

    ready = checks["database"]["status"] == "ok"
    if not ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return {"status": "ready" if ready else "not_ready", "checks": checks}

@router.get("/api/user")
async def get_user(user: Dict = Depends(require_auth)):
    """Get current user info"""
    return user

PLUGIN_HEALTH_TIMEOUT_SECONDS = 6.0


async def _bounded_health(plugin) -> Dict:
    try:
        return await asyncio.wait_for(asyncio.to_thread(plugin.health_check), PLUGIN_HEALTH_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        return {"status": "unhealthy", "name": getattr(plugin, "name", "?"), "error": "health check timed out"}
    except Exception as e:  # noqa: BLE001 - one plugin's failure is its own status
        return {"status": "unhealthy", "name": getattr(plugin, "name", "?"), "error": str(e)[:200]}


@router.get("/api/plugins")
async def list_plugins(user: Dict = Depends(require_role("viewer"))):
    """List all available plugins and their status"""
    # Health checks make blocking network calls (ArgoCD, executors: seconds each when
    # a backend is down): run them side by side in threads, each bounded.
    loaded = [p for p in (plugin_registry.get_plugin(n) for n in plugin_registry.list_plugins()) if p]
    healths = await asyncio.gather(*(_bounded_health(p) for p in loaded))
    plugins_list = [{**p.get_info(), "health": h} for p, h in zip(loaded, healths)]
    # Report plugins that failed to import too; otherwise a broken plugin is
    # indistinguishable from one that was never installed.
    return {
        "plugins": plugins_list,
        "failed": [
            {"name": name, "error": reason}
            for name, reason in plugins.discovery_failures.items()
        ],
        # Turned off by PLUGINS_ENABLED / PLUGINS_DISABLED.
        "disabled": sorted(plugins.disabled_plugins),
    }

@router.get("/api/plugins/{plugin_name}/health")
async def plugin_health(plugin_name: str, user: Dict = Depends(require_role("viewer"))):
    """Check health of a specific plugin"""
    plugin = plugin_registry.get_plugin(plugin_name)
    if not plugin:
        raise HTTPException(status_code=404, detail="Plugin not found")
    return await _bounded_health(plugin)

@router.get("/", response_class=HTMLResponse)
async def root(request: Request, diffplane_auth: Optional[str] = Cookie(None)):
    """Serve the main HTML page"""
    index_path = Path("web/index.html")
    if not index_path.exists():
        return HTMLResponse(content="<h1>Diffplane</h1><p>Web interface not found</p>", status_code=404)
    
    html_content = index_path.read_text()
    
    # Check if user is authenticated
    user = verify_auth_cookie(diffplane_auth) if diffplane_auth else None
    
    if user:
        # User is logged in - show main app, hide login
        html_content = html_content.replace(
            'id="login-screen" class="login-screen" style="display: flex;"',
            'id="login-screen" class="login-screen" style="display: none;"'
        )
        html_content = html_content.replace(
            'id="main-app" style="display: none;"',
            'id="main-app" style="display: block;"'
        )
        # Escape identity before interpolation: these values originate from the
        # session cookie and must never be able to inject markup.
        safe_username = html.escape(str(user["username"]), quote=True)
        safe_role = html.escape(str(user["role"]).upper(), quote=True)
        html_content = html_content.replace(
            '<span class="user-name" id="user-name"></span>',
            f'<span class="user-name" id="user-name">{safe_username}</span>'
        )
        html_content = html_content.replace(
            '<span class="user-badge" id="user-role"></span>',
            f'<span class="user-badge" id="user-role">{safe_role}</span>'
        )
    else:
        # Check for error parameter
        error = request.query_params.get("error")
        if error == "invalid":
            html_content = html_content.replace(
                '<div id="login-error" class="error-message" style="display: none;"></div>',
                '<div id="login-error" class="error-message" style="display: block;">Invalid username or password</div>'
            )
    
    return HTMLResponse(content=html_content)

# Request logging middleware.
# Headers are deliberately never logged: they carry the session cookie and
# bearer tokens, and DEBUG logs are routinely shipped to aggregators.
