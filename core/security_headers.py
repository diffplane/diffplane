"""Browser security headers on every response (main.py installs them).

The UI uses inline scripts and handlers, so the policy does not restrict scripts
yet; it stops framing (clickjacking an Approve or Deploy button), plugins and
<base> rewrites, and forms posting elsewhere.
"""

from fastapi import FastAPI, Request

from core.settings import settings

SECURITY_HEADERS = {
    "Content-Security-Policy": "frame-ancestors 'none'; object-src 'none'; base-uri 'self'; form-action 'self'",
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}
HSTS = "max-age=31536000; includeSubDomains"


def install(app: FastAPI) -> None:
    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        if settings.cookie_secure:
            # Served over HTTPS (that is what COOKIE_SECURE says): browsers keep to it.
            response.headers.setdefault("Strict-Transport-Security", HSTS)
        return response
