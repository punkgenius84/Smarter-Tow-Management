"""Tow requests from the company's own website (owner request 2026-12-25).

The public side does one thing: put a request in the company's review queue. It can't
create, change or dispatch a job, read anything back, or learn whether a key belongs to a
company it doesn't already know. A dispatcher calls the customer, then either takes the
request as a call (the regular New call form creates a ``source = web`` job, and the
request is linked to it) or dismisses it.

**Which company:** the website sends the company's intake key in ``X-Intake-Key``. Only the
key's sha256 is stored (``web_intake.key_hash``), so the key names the company; nothing in
the body can. The owner makes, replaces or turns off the key (``company.settings.manage``).

**Spam:** budgets per key and per client address, a hidden honeypot field, short field
limits, no links in free text, and a duplicate check (same phone and pickup within
``DUPLICATE_WINDOW`` is the same request). Requests from a browser must come from an origin
listed in ``WEB_INTAKE_ALLOWED_ORIGINS``; a server-side caller (a website's backend
function) sends no Origin and needs only the key.

**Alert:** when a request lands, an email goes to the company's alert address (if one is
set and mail is configured). Sending happens after the response and never affects it.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.authz import require_permission
from app.dispatch_validation import InvalidValue, normalize_email, normalize_phone
from app.errors import NotFound
from app.job_models import Job, JobSource, ServiceType
from app.mail import MailDeliveryError, Message, app_base_url, get_mailer
from app.models import AuditEvent, Company
from app.rate_limits import hit, limit_key
from app.tenant import TenantContext
from app.web_request_models import WebIntake, WebRequest, WebRequestLead, WebRequestStatus

logger = logging.getLogger("stm.web_requests")

COMPANY_SETTINGS_MANAGE = "company.settings.manage"
JOBS_CREATE = "jobs.create"

KEY_PREFIX = "stmwi_"
KEY_HINT_CHARS = 10
DUPLICATE_WINDOW = timedelta(minutes=15)

# Budgets. A small shop's website gets a handful of requests a day; these stop a script.
PER_CLIENT_PER_10_MIN = 20  # every attempt from one address, good key or not
PER_COMPANY_PER_10_MIN = 20
PER_COMPANY_PER_DAY = 150
TEN_MINUTES = 10 * 60
ONE_DAY = 24 * 60 * 60

LIST_LIMIT = 200

_LINK = re.compile(r"(https?:|www\.|://|<|>)", re.IGNORECASE)
_ORIGIN = re.compile(r"^https://[a-z0-9.-]+(:[0-9]{1,5})?$")


class WebRequestError(ValueError):
    """The request isn't valid (422). Messages are written for the person filling the form."""


class InvalidIntakeKey(Exception):
    """Missing, unknown or turned-off key (401). One answer for all three."""


class OriginNotAllowed(Exception):
    """A browser request from a page that isn't on the allowed list (403)."""


class WebRequestConflict(Exception):
    """The request was already taken or dismissed (409)."""


# ------------------------------------------------------------------ owner settings


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _audit(db: Session, actor: TenantContext | None, company_id, action: str, target, **details):
    db.add(
        AuditEvent(
            company_id=company_id,
            actor_user_id=actor.user_id if actor else None,
            action=action,
            target_type="web_request" if action.startswith("web_request.") else "web_intake",
            target_id=str(target),
            details=details,
        )
    )


def _intake_row(db: Session, actor: TenantContext, *, lock: bool = False) -> WebIntake | None:
    query = select(WebIntake).where(WebIntake.company_id == actor.company_id)
    return db.scalar(query.with_for_update() if lock else query)


def intake_settings(db: Session, actor: TenantContext) -> dict[str, Any]:
    require_permission(db, actor, COMPANY_SETTINGS_MANAGE)
    row = _intake_row(db, actor)
    return {
        "enabled": bool(row and row.key_hash),
        "key_hint": row.key_hint if row else None,
        "alert_email": row.alert_email if row else None,
        "updated_at": row.updated_at if row else None,
    }


def _upsert(db: Session, actor: TenantContext) -> WebIntake:
    row = _intake_row(db, actor, lock=True)
    if row is None:
        row = WebIntake(company_id=actor.company_id)
        db.add(row)
    row.updated_by_user_id = actor.user_id
    row.updated_at = func.now()
    return row


def create_intake_key(db: Session, actor: TenantContext) -> tuple[str, dict[str, Any]]:
    """Make a new key (replacing any old one, which stops working at once). The key is
    returned here only; the server keeps its hash."""
    require_permission(db, actor, COMPANY_SETTINGS_MANAGE)
    key = KEY_PREFIX + secrets.token_urlsafe(32)
    row = _upsert(db, actor)
    replaced = row.key_hint
    row.key_hash, row.key_hint = _hash(key), key[:KEY_HINT_CHARS]
    _audit(
        db, actor, actor.company_id, "web_intake.key_created", actor.company_id,
        key_hint=row.key_hint, replaced_hint=replaced,
    )
    db.flush()
    return key, intake_settings(db, actor)


def turn_off_intake(db: Session, actor: TenantContext) -> dict[str, Any]:
    require_permission(db, actor, COMPANY_SETTINGS_MANAGE)
    row = _intake_row(db, actor, lock=True)
    if row is not None and row.key_hash:
        old = row.key_hint
        row.key_hash = row.key_hint = None
        row.updated_by_user_id, row.updated_at = actor.user_id, func.now()
        _audit(
            db, actor, actor.company_id, "web_intake.key_removed", actor.company_id, key_hint=old
        )
        db.flush()
    return intake_settings(db, actor)


def set_alert_email(db: Session, actor: TenantContext, *, email: str | None) -> dict[str, Any]:
    require_permission(db, actor, COMPANY_SETTINGS_MANAGE)
    cleaned = None
    if email is not None and email.strip():
        try:
            cleaned = normalize_email(email)
        except InvalidValue as exc:
            raise WebRequestError(str(exc)) from exc
    row = _upsert(db, actor)
    if row.alert_email != cleaned:
        old, row.alert_email = row.alert_email, cleaned
        _audit(
            db, actor, actor.company_id, "web_intake.alert_email_changed", actor.company_id,
            old=old, new=cleaned,
        )
    db.flush()
    return intake_settings(db, actor)


# ------------------------------------------------------------------ the public form


def allowed_origins(env: Mapping[str, str] | None = None) -> frozenset[str]:
    """Pages allowed to post from a browser, from ``WEB_INTAKE_ALLOWED_ORIGINS``
    (comma-separated ``https://host`` values, no paths)."""
    raw = (env if env is not None else os.environ).get("WEB_INTAKE_ALLOWED_ORIGINS", "")
    found = set()
    for part in raw.split(","):
        origin = part.strip().rstrip("/").lower()
        if origin and _ORIGIN.match(origin):
            found.add(origin)
    return frozenset(found)


def check_origin(origin: str | None) -> str | None:
    """No Origin (a server calling) is fine. A browser's Origin must be on the list."""
    if origin is None:
        return None
    cleaned = origin.strip().rstrip("/").lower()
    if cleaned not in allowed_origins():
        raise OriginNotAllowed()
    return cleaned


_SERVICE_WORDS: dict[str, str] = {
    "tow": "tow", "towing": "tow", "tow truck": "tow", "need a tow": "tow",
    "transport": "transport", "vehicle transport": "transport",
    "long distance towing": "transport", "long distance tow": "transport",
    "accident": "accident_recovery", "accident recovery": "accident_recovery",
    "jump": "jump_start", "jump start": "jump_start", "jumpstart": "jump_start",
    "dead battery": "jump_start", "battery jump": "jump_start",
    "lockout": "lockout", "lock out": "lockout", "locked out": "lockout",
    "car lockout": "lockout", "vehicle lockout": "lockout",
    "tire": "tire_change", "tire change": "tire_change", "flat tire": "tire_change",
    "flat tire change": "tire_change",
    "fuel": "fuel_delivery", "fuel delivery": "fuel_delivery", "out of gas": "fuel_delivery",
    "gas delivery": "fuel_delivery",
    "winch": "winch_out", "winch out": "winch_out", "winchout": "winch_out",
    "winching": "winch_out", "stuck": "winch_out",
}
# Shop work, not a truck: the request is flagged as a shop lead.
_SHOP_WORDS = ("repair", "diagnos", "maintenance", "inspection", "oil", "brake", "mechanic",
               "tune", "engine", "transmission", "a/c", "ac service", "alignment")
# A "when" that means they only want a price.
_QUOTE_WORDS = ("pricing", "price", "quote", "estimate")


def _service(raw: object) -> tuple[str | None, str | None]:
    """(our service type if the pick maps to one, the visitor's own words)."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None, None
    if not isinstance(raw, str):
        raise WebRequestError("Service must be text.")
    label = " ".join(raw.split())[:60]
    if _LINK.search(label) or any(ord(ch) < 32 for ch in label):
        raise WebRequestError("Please pick a service from the list.")
    words = label.replace("_", " ").replace("-", " ").lower()
    words = " ".join(words.split())
    if words.replace(" ", "_") in {s.value for s in ServiceType}:
        return words.replace(" ", "_"), label
    return _SERVICE_WORDS.get(words), label


def _lead(service_label: str | None, when_needed: str | None) -> str:
    label = (service_label or "").lower()
    if any(word in label for word in _SHOP_WORDS):
        return WebRequestLead.SHOP.value
    if any(word in (when_needed or "").lower() for word in _QUOTE_WORDS):
        return WebRequestLead.QUOTE.value
    return WebRequestLead.SERVICE.value


def _coordinate(value: object, label: str, limit: int) -> Decimal | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool):
        raise WebRequestError(f"The {label} from your location isn't a number.")
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation as exc:
        raise WebRequestError(f"The {label} from your location isn't a number.") from exc
    if not number.is_finite() or abs(number) > limit:
        raise WebRequestError(f"The {label} from your location is out of range.")
    return number.quantize(Decimal("0.000001"))


def _text(
    value: object, label: str, max_len: int, *, required: bool = False, lines: bool = False
) -> str | None:
    if value is None:
        if required:
            raise WebRequestError(f"Please enter {label}.")
        return None
    if not isinstance(value, str):
        raise WebRequestError(f"{label.capitalize()} must be text.")
    if lines:
        parts = [" ".join(line.split()) for line in value.replace("\r", "").split("\n")]
        cleaned = "\n".join(part for part in parts if part)
    else:
        cleaned = " ".join(value.split())
    if not cleaned:
        if required:
            raise WebRequestError(f"Please enter {label}.")
        return None
    if len(cleaned) > max_len:
        raise WebRequestError(f"Please keep {label} under {max_len} characters.")
    if any(ord(ch) < 32 and ch != "\n" for ch in cleaned) or "\x7f" in cleaned:
        raise WebRequestError(f"{label.capitalize()} has characters we can't accept.")
    if _LINK.search(cleaned):
        raise WebRequestError(f"Please leave links out of {label}.")
    return cleaned


def clean_submission(data: Mapping[str, Any]) -> dict[str, Any]:
    """Validate what the form sent. Unknown fields are ignored (never stored)."""
    try:
        phone = normalize_phone(_text(data.get("phone"), "your phone number", 40, required=True))
    except InvalidValue as exc:
        raise WebRequestError(f"Phone number: {exc}") from exc
    email = _text(data.get("email"), "your email", 254)
    if email:
        try:
            email = normalize_email(email)
        except InvalidValue as exc:
            raise WebRequestError("That email address doesn't look right.") from exc
    service, service_label = _service(data.get("service"))
    when_needed = _text(data.get("when_needed"), "when you need us", 100)
    vehicle = _text(data.get("vehicle"), "the vehicle", 120)
    if vehicle is None:
        parts = [
            _text(data.get(field), label, max_len)
            for field, label, max_len in (
                ("vehicle_year", "the vehicle year", 4),
                ("vehicle_color", "the vehicle color", 30),
                ("vehicle_make", "the vehicle make", 40),
                ("vehicle_model", "the vehicle model", 60),
            )
        ]
        vehicle = " ".join(part for part in parts if part)[:120] or None
    lat = _coordinate(data.get("pickup_lat"), "latitude", 90)
    lng = _coordinate(data.get("pickup_lng"), "longitude", 180)
    if (lat is None) != (lng is None):
        lat = lng = None  # half a location is no location
    return {
        "customer_name": _text(data.get("name"), "your name", 120, required=True),
        "phone": phone,
        "email": email,
        "pickup_address": _text(data.get("pickup_address"), "where you are", 300,
                                required=True),
        "pickup_lat": lat,
        "pickup_lng": lng,
        "destination_address": _text(data.get("dropoff_address"), "where it needs to go", 300),
        "service": service,
        "service_label": service_label,
        "lead": _lead(service_label, when_needed),
        "vehicle": vehicle,
        "problem": _text(data.get("problem"), "what happened", 1000, lines=True),
        "when_needed": when_needed,
    }


def _dedupe_hash(company_id: UUID, values: Mapping[str, Any]) -> str:
    material = "|".join(
        [str(company_id), values["phone"], " ".join(values["pickup_address"].lower().split())]
    )
    return hashlib.sha256(material.encode()).hexdigest()


@dataclass(frozen=True)
class Alert:
    to: str
    subject: str
    text: str
    idempotency_key: str


@dataclass(frozen=True)
class Received:
    request_id: UUID | None  # None when the honeypot caught a bot (nothing was stored)
    created: bool
    alert: Alert | None = None

    @property
    def reference(self) -> str:
        """A short number the customer can quote. A bot caught by the honeypot gets a
        random one that looks the same, so it can't tell it was caught."""
        if self.request_id is None:
            return secrets.token_hex(4).upper()
        return self.request_id.hex[:8].upper()


def _company_for_key(db: Session, key: str | None) -> Company:
    if not key or not isinstance(key, str) or not key.startswith(KEY_PREFIX) or len(key) > 100:
        raise InvalidIntakeKey()
    company = db.scalar(
        select(Company)
        .join(WebIntake, WebIntake.company_id == Company.id)
        .where(WebIntake.key_hash == _hash(key), Company.is_active.is_(True))
    )
    if company is None:
        raise InvalidIntakeKey()
    return company


def submit(
    db: Session,
    *,
    key: str | None,
    data: Mapping[str, Any],
    origin: str | None,
    client_ip: str,
) -> Received:
    """Put one website request in the company's queue (or return the one already there)."""
    hit(
        db, limit_key("web-intake-client", client_ip), limit=PER_CLIENT_PER_10_MIN,
        window_seconds=TEN_MINUTES, detail="Too many requests. Please call us instead.",
    )
    site = check_origin(origin)
    company = _company_for_key(db, key)
    # Every attempt with a good key counts against the company's budget, including ones
    # the honeypot or field checks then refuse, so many senders can't get around it with
    # bad submissions (ChatGPT review of #129).
    for window, limit in ((TEN_MINUTES, PER_COMPANY_PER_10_MIN), (ONE_DAY, PER_COMPANY_PER_DAY)):
        hit(
            db, limit_key("web-intake-company", company.id, window), limit=limit,
            window_seconds=window, detail="Too many requests. Please call us instead.",
        )
    if isinstance(data.get("website"), str) and data["website"].strip():
        # Honeypot: a hidden field people never see. Bots fill it; answer as if it worked.
        logger.info("web request honeypot", extra={"company_id": str(company.id)})
        return Received(request_id=None, created=False)
    values = clean_submission(data)
    dedupe = _dedupe_hash(company.id, values)
    # One per company at a time, so two copies of a double-click can't both be stored.
    db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(f"wr:{company.id}", 0))))
    existing = db.scalar(
        select(WebRequest.id).where(
            WebRequest.company_id == company.id,
            WebRequest.dedupe_hash == dedupe,
            WebRequest.received_at > func.now() - DUPLICATE_WINDOW,
        )
    )
    if existing is not None:
        return Received(request_id=existing, created=False)
    request = WebRequest(company_id=company.id, dedupe_hash=dedupe, site_origin=site, **values)
    db.add(request)
    db.flush()
    _audit(db, None, company.id, "web_request.received", request.id, site_origin=site)
    intake = db.get(WebIntake, company.id)
    alert = None
    if intake is not None and intake.alert_email:
        alert = _alert(company, request, intake.alert_email)
    return Received(request_id=request.id, created=True, alert=alert)


def _one_line(value: str | None, fallback: str = "not given") -> str:
    if not value:
        return fallback
    return " ".join(value.split())[:300]


def _alert(company: Company, request: WebRequest, to: str) -> Alert:
    kind = {
        "shop": "This looks like shop work, not a tow. It's in Quote callbacks.",
        "quote": "They're only pricing it for now. It's in Quote callbacks.",
    }.get(request.lead)
    tow = request.lead == WebRequestLead.SERVICE.value
    lines = [
        f"A request just came in from the {company.name} website.",
        "",
        f"Name: {_one_line(request.customer_name)}",
        f"Phone: {request.phone}",
        f"Email: {_one_line(request.email)}",
        f"Pickup: {_one_line(request.pickup_address)}",
        f"Drop-off: {_one_line(request.destination_address)}",
        f"Service: {_one_line(request.service_label, 'not chosen')}",
        f"Vehicle: {_one_line(request.vehicle)}",
        f"When: {_one_line(request.when_needed)}",
        f"What happened: {_one_line(request.problem)}",
        *([kind] if kind else []),
        "",
        (
            "Call the customer to confirm the location and price, then take it as a call from "
            "Web tow requests on the dispatch board."
            if tow
            else "Call the customer back with a quote. It's under Quote callbacks on the "
            "dispatch board."
        ),
    ]
    lines.append(app_base_url())
    lines += ["", "Nothing has been dispatched. This request came from a public web form, so "
                  "treat it as unconfirmed until you've spoken to the customer."]
    return Alert(
        to=to,
        subject=(
            f"{'New web tow request' if tow else 'New website quote request'}: "
            f"{_one_line(request.customer_name)}"
        )[:150],
        text="\n".join(lines),
        idempotency_key=f"web-request:{request.id}",
    )


def send_alert(alert: Alert) -> None:
    """Best effort, after the response. A mail problem is logged and the request stays queued."""
    mailer = get_mailer()
    if not mailer.enabled:
        return
    try:
        mailer.send(Message(to=alert.to, subject=alert.subject, text=alert.text,
                            idempotency_key=alert.idempotency_key))
    except MailDeliveryError as exc:
        logger.warning("web request alert not sent", extra={"kind": exc.kind})
    except Exception:  # pragma: no cover - never let an alert break anything
        logger.exception("web request alert failed")


# ------------------------------------------------------------------ dispatch review


QUEUES: dict[str, tuple[str, ...]] = {
    # "Come get my car": the dispatch board's queue.
    "dispatch": (WebRequestLead.SERVICE.value,),
    # Shop work and "just pricing it": the shop calls back with a quote (owner, 2026-12-25).
    "quote": (WebRequestLead.QUOTE.value, WebRequestLead.SHOP.value),
}


def list_requests(
    db: Session,
    actor: TenantContext,
    *,
    status: str = WebRequestStatus.NEW.value,
    queue: str | None = None,
) -> list[WebRequest]:
    require_permission(db, actor, JOBS_CREATE)
    if status not in {s.value for s in WebRequestStatus}:
        raise WebRequestError("Unknown status.")
    if queue is not None and queue not in QUEUES:
        raise WebRequestError("Unknown queue.")
    query = select(WebRequest).where(
        WebRequest.company_id == actor.company_id, WebRequest.status == status
    )
    if queue is not None:
        query = query.where(WebRequest.lead.in_(QUEUES[queue]))
    order = WebRequest.received_at.asc() if status == "new" else WebRequest.received_at.desc()
    return list(db.scalars(query.order_by(order).limit(LIST_LIMIT)))


def count_new(db: Session, actor: TenantContext) -> dict[str, int]:
    require_permission(db, actor, JOBS_CREATE)
    rows = db.execute(
        select(WebRequest.lead, func.count())
        .where(WebRequest.company_id == actor.company_id, WebRequest.status == "new")
        .group_by(WebRequest.lead)
    ).all()
    by_lead = {lead: n for lead, n in rows}
    return {name: sum(by_lead.get(lead, 0) for lead in leads) for name, leads in QUEUES.items()}


def _open_request(db: Session, actor: TenantContext, request_id: UUID) -> WebRequest:
    request = db.scalar(
        select(WebRequest)
        .where(WebRequest.id == request_id, WebRequest.company_id == actor.company_id)
        .with_for_update()
    )
    if request is None:
        raise NotFound("Web request not found.")
    if request.status != WebRequestStatus.NEW.value:
        raise WebRequestConflict(
            "Someone already took or dismissed this request. Refresh to see the latest."
        )
    return request


def dismiss(db: Session, actor: TenantContext, *, request_id: UUID, reason: str) -> WebRequest:
    require_permission(db, actor, JOBS_CREATE)
    cleaned = " ".join((reason or "").split())
    if not cleaned or len(cleaned) > 200:
        raise WebRequestError("Give a short reason (at most 200 characters).")
    request = _open_request(db, actor, request_id)
    request.status = WebRequestStatus.DISMISSED.value
    request.dismiss_reason = cleaned
    request.reviewed_by_user_id, request.reviewed_at = actor.user_id, func.now()
    _audit(db, actor, actor.company_id, "web_request.dismissed", request.id, reason=cleaned)
    db.flush()
    db.refresh(request)
    return request


def accept(db: Session, actor: TenantContext, *, request_id: UUID, job_id: UUID) -> WebRequest:
    """Link the request to the call a dispatcher just created from it."""
    require_permission(db, actor, JOBS_CREATE)
    request = _open_request(db, actor, request_id)
    job = db.scalar(select(Job).where(Job.id == job_id, Job.company_id == actor.company_id))
    if job is None:
        raise NotFound("Job not found.")
    if job.source != JobSource.WEB.value:
        raise WebRequestError("Only a call taken as a web request can be linked to one.")
    if db.scalar(select(WebRequest.id).where(WebRequest.job_id == job.id)):
        raise WebRequestConflict("That call is already linked to another web request.")
    request.status = WebRequestStatus.ACCEPTED.value
    request.job_id = job.id
    request.reviewed_by_user_id, request.reviewed_at = actor.user_id, func.now()
    _audit(db, actor, actor.company_id, "web_request.accepted", request.id, job_number=job.number)
    db.flush()
    db.refresh(request)
    return request
