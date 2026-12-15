"""Response headers that every API response carries (security review 2026-12).

The API only ever returns JSON or attachment downloads, never pages, so it can be strict:
nothing may be cached (responses hold customer names, addresses and prices), nothing may
be framed or sniffed as another type, and no referrer leaves. A route that already sets one
of these (attachment downloads set their own Cache-Control and sandbox CSP) keeps its own
value. Headers for the web app's own pages (its CSP, and HSTS for the whole host) belong
to the front door that serves them; see docs/DEPLOYMENT.md.
"""

from fastapi import FastAPI, Request

API_PREFIX = "/api/"

API_SECURITY_HEADERS: dict[str, str] = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
}


def install_security_headers(app: FastAPI) -> None:
    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith(API_PREFIX):
            for name, value in API_SECURITY_HEADERS.items():
                response.headers.setdefault(name, value)
        return response
