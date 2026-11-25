from fastapi import FastAPI

from app.auth import router as auth_router

app = FastAPI(
    title="Smarter Tow Management API",
    version="0.1.0",
    description="API foundation for Smarter Tow Management.",
)


@app.get("/api/v1/health", tags=["operations"])
def health_check() -> dict[str, str]:
    """Return process health; this endpoint does not imply database readiness."""
    return {"status": "ok", "service": "smarter-tow-management-api"}


app.include_router(auth_router)
