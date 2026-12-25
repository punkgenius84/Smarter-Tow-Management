"""Website tow requests: the public form endpoint, the dispatch review queue and the
owner's website-key settings (owner request 2026-12-25; see ``app.web_requests``)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Body, FastAPI, Header, Query, Request, status
from fastapi.responses import JSONResponse, Response
from pydantic import Field

from app import auth, web_requests
from app.api.deps import DB, Reader, Writer
from app.api.schemas import In, Out

PUBLIC_PATH = "/api/v1/public/web-requests"
CALL_US = "This form can't send requests right now. Please call us instead."

public_router = APIRouter(prefix="/api/v1/public", tags=["website: tow requests"])
router = APIRouter(prefix="/api/v1/companies/{company_id}", tags=["website: tow requests"])


# ------------------------------------------------------------------ the public form


class ReceivedOut(Out):
    received: bool
    reference: str
    message: str


@public_router.post(
    "/web-requests", response_model=ReceivedOut, status_code=status.HTTP_201_CREATED
)
def receive_web_request(
    request: Request,
    background: BackgroundTasks,
    db: DB,
    payload: Annotated[dict[str, Any], Body()],
    intake_key: Annotated[str | None, Header(alias="X-Intake-Key")] = None,
):
    """A tow request from the company's website. It waits for a dispatcher; nothing is
    dispatched. The company comes from the key, never from the body."""
    result = web_requests.submit(
        db,
        key=intake_key,
        data=payload,
        origin=request.headers.get("origin"),
        client_ip=auth.client_ip(request),
    )
    db.commit()
    if result.alert is not None:
        background.add_task(web_requests.send_alert, result.alert)
    return {
        "received": True,
        "reference": result.reference,
        "message": "Thanks, we got your request. We'll call you shortly to confirm the "
        "location and price. If you need help right now, please call us.",
    }


def install_web_intake_cors(app: FastAPI) -> None:
    """CORS for the public form endpoint only, and only for origins the operator listed in
    ``WEB_INTAKE_ALLOWED_ORIGINS``. Every other route keeps the API's same-origin rules."""

    def _cors_headers(origin: str) -> dict[str, str]:
        return {
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Allow-Methods": "POST",
            "Access-Control-Allow-Headers": "Content-Type, X-Intake-Key",
            "Access-Control-Max-Age": "600",
            "Cross-Origin-Resource-Policy": "cross-origin",
            "Vary": "Origin",
        }

    @app.middleware("http")
    async def web_intake_cors(request: Request, call_next):
        if request.url.path.rstrip("/") != PUBLIC_PATH:
            return await call_next(request)
        origin = request.headers.get("origin")
        allowed = (
            origin is not None
            and origin.strip().rstrip("/").lower() in web_requests.allowed_origins()
        )
        if request.method == "OPTIONS":
            if not allowed:
                return Response(status_code=status.HTTP_403_FORBIDDEN)
            return Response(status_code=status.HTTP_204_NO_CONTENT, headers=_cors_headers(origin))
        response = await call_next(request)
        if allowed:
            for name, value in _cors_headers(origin).items():
                response.headers[name] = value
        return response


def install_web_request_errors(app: FastAPI) -> None:
    async def bad_key(_: Request, __: Exception) -> JSONResponse:
        return JSONResponse(status_code=401, content={"detail": CALL_US, "code": "intake_key"})

    async def bad_origin(_: Request, __: Exception) -> JSONResponse:
        return JSONResponse(status_code=403, content={"detail": CALL_US, "code": "origin"})

    async def invalid(_: Request, exc: Exception) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    async def conflict(_: Request, exc: Exception) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    app.add_exception_handler(web_requests.InvalidIntakeKey, bad_key)
    app.add_exception_handler(web_requests.OriginNotAllowed, bad_origin)
    app.add_exception_handler(web_requests.WebRequestError, invalid)
    app.add_exception_handler(web_requests.WebRequestConflict, conflict)


# ------------------------------------------------------------------ dispatch review


class WebRequestOut(Out):
    id: UUID
    status: str
    lead: str
    customer_name: str
    phone: str
    email: str | None
    pickup_address: str
    pickup_lat: Decimal | None
    pickup_lng: Decimal | None
    destination_address: str | None
    service: str | None
    service_label: str | None
    vehicle: str | None
    problem: str | None
    when_needed: str | None
    site_origin: str | None
    received_at: datetime
    reviewed_at: datetime | None
    job_id: UUID | None
    dismiss_reason: str | None


class CountOut(Out):
    dispatch: int
    quote: int


class DismissIn(In):
    reason: str = Field(max_length=400)


class AcceptIn(In):
    job_id: UUID


@router.get("/web-requests", response_model=list[WebRequestOut])
def list_web_requests(
    actor: Reader,
    db: DB,
    status_filter: Annotated[str, Query(alias="status")] = "new",
    queue: Annotated[str | None, Query(max_length=20)] = None,
):
    """``queue=dispatch`` is "come get my car"; ``queue=quote`` is shop work and price
    checks for the shop to call back on. No queue lists both."""
    return web_requests.list_requests(db, actor, status=status_filter, queue=queue)


@router.get("/web-requests/count", response_model=CountOut)
def count_web_requests(actor: Reader, db: DB):
    return web_requests.count_new(db, actor)


@router.post("/web-requests/{request_id}/dismiss", response_model=WebRequestOut)
def dismiss_web_request(request_id: UUID, body: DismissIn, actor: Writer, db: DB):
    row = web_requests.dismiss(db, actor, request_id=request_id, reason=body.reason)
    db.commit()
    return row


@router.post("/web-requests/{request_id}/accept", response_model=WebRequestOut)
def accept_web_request(request_id: UUID, body: AcceptIn, actor: Writer, db: DB):
    row = web_requests.accept(db, actor, request_id=request_id, job_id=body.job_id)
    db.commit()
    return row


# ------------------------------------------------------------------ owner settings


class IntakeOut(Out):
    enabled: bool
    key_hint: str | None
    alert_email: str | None
    updated_at: datetime | None


class CreatedKeyOut(IntakeOut):
    key: str  # shown once; the server keeps only its hash


class AlertEmailIn(In):
    email: str | None = Field(default=None, max_length=254)


@router.get("/web-intake", response_model=IntakeOut)
def get_web_intake(actor: Reader, db: DB):
    return web_requests.intake_settings(db, actor)


@router.post("/web-intake/key", response_model=CreatedKeyOut, status_code=201)
def create_web_intake_key(actor: Writer, db: DB):
    key, settings = web_requests.create_intake_key(db, actor)
    db.commit()
    return {**settings, "key": key}


@router.post("/web-intake/key/remove", response_model=IntakeOut)
def remove_web_intake_key(actor: Writer, db: DB):
    settings = web_requests.turn_off_intake(db, actor)
    db.commit()
    return settings


@router.put("/web-intake/alert-email", response_model=IntakeOut)
def set_web_intake_alert_email(body: AlertEmailIn, actor: Writer, db: DB):
    settings = web_requests.set_alert_email(db, actor, email=body.email)
    db.commit()
    return settings
