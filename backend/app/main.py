from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.errors import install_error_handlers
from app.api.routes_attachments import router as attachments_router
from app.api.routes_fleet import router as fleet_router
from app.api.routes_fleet_upkeep import router as fleet_upkeep_router
from app.api.routes_impound import router as impound_router
from app.api.routes_jobs import router as jobs_router
from app.api.routes_notices import router as notices_router
from app.api.routes_payments import router as payments_router
from app.api.routes_pricing import router as pricing_router
from app.api.routes_reports import router as reports_router
from app.api.routes_team import public_router as invites_router
from app.api.routes_team import router as team_router
from app.api.routes_web_requests import install_web_intake_cors, install_web_request_errors
from app.api.routes_web_requests import public_router as web_requests_public_router
from app.api.routes_web_requests import router as web_requests_router
from app.auth import router as auth_router
from app.config_check import is_strict, require_valid
from app.db import SessionLocal, engine
from app.db_roles import assert_safe_runtime_role
from app.email_verify import router as email_verify_router
from app.locations import LocationPurger
from app.mail import get_mailer
from app.mfa_routes import router as mfa_router
from app.notifications import NoticeSender
from app.observability import configure_logging, install_request_context
from app.password_reset import router as password_reset_router
from app.readiness import router as operations_router
from app.request_limits import install_request_limits
from app.security_headers import install_security_headers

configure_logging()


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    # In staging and production, refuse to start on any configuration problem, or if the
    # runtime DB role is a superuser, owner, or can bypass RLS / tamper with the audit
    # trail (ADR-0007 Phase 1).
    if is_strict():
        require_valid(purpose="web")
        assert_safe_runtime_role(engine)
    # The outbox sender runs only when a real mailer is configured, so tests and
    # deployments without mail start no thread.
    mailer = get_mailer()
    sender = NoticeSender(SessionLocal, mailer) if mailer.enabled else None
    if sender:
        sender.start()
    # Driver locations are kept LOCATION_RETENTION_DAYS; this deletes older rows on a schedule.
    purger = LocationPurger(SessionLocal)
    purger.start()
    try:
        yield
    finally:
        purger.stop()
        if sender:
            sender.stop()


def api_docs_urls(strict: bool) -> dict[str, str | None]:
    """Interactive API docs and the OpenAPI schema are for development only; staging and
    production don't serve them."""
    if strict:
        return {"docs_url": None, "redoc_url": None, "openapi_url": None}
    return {"docs_url": "/docs", "redoc_url": "/redoc", "openapi_url": "/openapi.json"}


app = FastAPI(
    title="Smarter Tow Management API",
    version="0.1.0",
    description="API foundation for Smarter Tow Management.",
    lifespan=lifespan,
    **api_docs_urls(is_strict()),
)

app.include_router(operations_router)
app.include_router(auth_router)
app.include_router(mfa_router)
app.include_router(password_reset_router)
app.include_router(email_verify_router)
app.include_router(jobs_router)
app.include_router(fleet_router)
app.include_router(fleet_upkeep_router)
app.include_router(impound_router)
app.include_router(payments_router)
app.include_router(reports_router)
app.include_router(notices_router)
app.include_router(attachments_router)
app.include_router(pricing_router)
app.include_router(team_router)
app.include_router(invites_router)
app.include_router(web_requests_router)
app.include_router(web_requests_public_router)
install_error_handlers(app)
install_web_request_errors(app)
install_request_context(app)
# Body size caps sit outside the routes and request context, so an oversized body is
# refused before it is read; the security headers below still wrap the 413.
install_request_limits(app)
# CORS for the website tow-request form only (its own allow-list; every other route stays
# same-origin). Outside the body cap so a preflight is answered without reading a body.
install_web_intake_cors(app)
# Installed last, so it is the outermost layer and also covers the 500 and 503 bodies that
# the request-context middleware writes.
install_security_headers(app)
