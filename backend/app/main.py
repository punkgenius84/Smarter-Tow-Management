import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.errors import install_error_handlers
from app.api.routes_fleet import router as fleet_router
from app.api.routes_jobs import router as jobs_router
from app.api.routes_pricing import router as pricing_router
from app.auth import router as auth_router
from app.db import engine
from app.db_roles import assert_safe_runtime_role
from app.mfa_routes import router as mfa_router


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    # In production, refuse to start if the runtime DB role is a superuser, owner, or can
    # bypass RLS / tamper with the audit trail (ADR-0007 Phase 1).
    if os.getenv("APP_ENV", "development").lower() == "production":
        assert_safe_runtime_role(engine)
    yield


app = FastAPI(
    title="Smarter Tow Management API",
    version="0.1.0",
    description="API foundation for Smarter Tow Management.",
    lifespan=lifespan,
)


@app.get("/api/v1/health", tags=["operations"])
def health_check() -> dict[str, str]:
    """Return process health; this endpoint does not imply database readiness."""
    return {"status": "ok", "service": "smarter-tow-management-api"}


app.include_router(auth_router)
app.include_router(mfa_router)
app.include_router(jobs_router)
app.include_router(fleet_router)
app.include_router(pricing_router)
install_error_handlers(app)
