from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.errors import install_error_handlers
from app.api.routes_attachments import router as attachments_router
from app.api.routes_fleet import router as fleet_router
from app.api.routes_fleet_upkeep import router as fleet_upkeep_router
from app.api.routes_impound import router as impound_router
from app.api.routes_jobs import router as jobs_router
from app.api.routes_payments import router as payments_router
from app.api.routes_pricing import router as pricing_router
from app.api.routes_team import public_router as invites_router
from app.api.routes_team import router as team_router
from app.auth import router as auth_router
from app.config_check import is_strict, require_valid
from app.db import engine
from app.db_roles import assert_safe_runtime_role
from app.mfa_routes import router as mfa_router
from app.observability import configure_logging, install_request_context
from app.readiness import router as operations_router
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
    yield


app = FastAPI(
    title="Smarter Tow Management API",
    version="0.1.0",
    description="API foundation for Smarter Tow Management.",
    lifespan=lifespan,
)

app.include_router(operations_router)
app.include_router(auth_router)
app.include_router(mfa_router)
app.include_router(jobs_router)
app.include_router(fleet_router)
app.include_router(fleet_upkeep_router)
app.include_router(impound_router)
app.include_router(payments_router)
app.include_router(attachments_router)
app.include_router(pricing_router)
app.include_router(team_router)
app.include_router(invites_router)
install_error_handlers(app)
install_request_context(app)
# Installed last, so it is the outermost layer and also covers the 500 and 503 bodies that
# the request-context middleware writes.
install_security_headers(app)
