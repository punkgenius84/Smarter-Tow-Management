"""Notice and letter records (Milestone 6 groundwork). Records only.

Staff record that a notice or letter was prepared for a party on the call, then what
happened to it: mailed (with an optional tracking number), delivered, returned (with the
reason), cancelled before mailing, or a note. This module never writes the letter, never
works out a deadline or whether a vehicle may be sold, never looks up an owner or address,
and never contacts a mail provider. Those need sourced, configurable rules first (issue #67).

Tenant rules as everywhere else: every query is pinned to ``actor.company_id`` and another
company's job, party or notice is "not found". Both tables are append-only; status is derived
from the events. Every write locks the job row first, is idempotent (a retry with the same
key and body replays; a different body is a 409) and is audited.

Who may do what:

- ``notices.view``: see a job's notices and their history.
- ``notices.manage``: prepare a notice and record what happened to it.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.authz import effective_permissions, require_permission
from app.fleet_upkeep import company_today
from app.impound import _is_superseded, _names
from app.impound_models import JobParty
from app.jobs import (
    IdempotencyConflict,
    JobConflict,
    JobError,
    JobNotFound,
    _checked_key,
    _company_job,
    _request_hash,
)
from app.models import AuditEvent
from app.notice_models import (
    DATED_EVENTS,
    REASON_EVENTS,
    TERMINAL_EVENTS,
    NoticeEvent,
    NoticeEventKind,
    NoticeKind,
    NoticeMethod,
    NoticeRecord,
)
from app.tenant import TenantContext, scope_to_company

NOTICES_VIEW = "notices.view"
NOTICES_MANAGE = "notices.manage"

# Carrier tracking numbers: letters, digits, spaces and dashes (USPS is 20–22 digits).
_TRACKING = re.compile(r"[A-Za-z0-9][A-Za-z0-9 -]{3,39}")


class NoticeError(JobError):
    """Bad notice request (message is safe to show): HTTP 422."""


class NoticeNotFound(JobNotFound):
    """No such job, party or notice in this company: HTTP 404."""


class NoticeConflict(JobConflict):
    """The notice's history doesn't allow this now (already mailed, ended...): HTTP 409."""


# ----------------------------------------------------------------- helpers


def _text(value: Any, field: str, *, max_len: int, required: bool = False) -> str | None:
    if value is None:
        if required:
            raise NoticeError(f"{field} is required.")
        return None
    if not isinstance(value, str):
        raise NoticeError(f"{field} must be text.")
    cleaned = value.strip()
    if not cleaned:
        if required:
            raise NoticeError(f"{field} is required.")
        return None
    if len(cleaned) > max_len:
        raise NoticeError(f"{field} can be at most {max_len} characters.")
    return cleaned


def _choice(value: Any, kind: type, field: str) -> str:
    try:
        return kind(value).value
    except ValueError as exc:
        allowed = ", ".join(v.value for v in kind)
        raise NoticeError(f"Invalid {field} {value!r}; expected one of: {allowed}.") from exc


def _uuid(value: Any, what: str) -> UUID:
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except ValueError as exc:
        raise NoticeNotFound(f"{what} not found in this company.") from exc


def _day(db: Session, actor: TenantContext, value: Any, field: str) -> date:
    if value is None or value == "":
        raise NoticeError(f"{field} is required.")
    if isinstance(value, date) and not isinstance(value, datetime):
        day = value
    elif isinstance(value, str):
        try:
            day = date.fromisoformat(value.strip())
        except ValueError as exc:
            raise NoticeError(f"{field} must be a date such as 2026-12-15.") from exc
    else:
        raise NoticeError(f"{field} must be a date such as 2026-12-15.")
    if day > company_today(db, actor.company_id):
        raise NoticeError(f"{field} can't be in the future.")
    return day


def _audit(db: Session, actor: TenantContext, action: str, target_id: UUID, **details) -> None:
    db.add(
        AuditEvent(
            company_id=actor.company_id,
            actor_user_id=actor.user_id,
            action=action,
            target_type="notice",
            target_id=str(target_id),
            details=details,
        )
    )


def _replay(db: Session, actor: TenantContext, model, *, key: str, request_hash: str, who):
    row = db.scalar(
        select(model).where(model.company_id == actor.company_id, model.idempotency_key == key)
    )
    if row is None:
        return None
    if getattr(row, who) != actor.user_id or row.request_hash != request_hash:
        raise IdempotencyConflict("This idempotency key was already used for a different request.")
    return row


def _insert(db: Session, actor: TenantContext, row, *, who: str):
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
    except IntegrityError as exc:
        # A concurrent retry with the same key won the race: replay it. Otherwise a second
        # "mailed" or a second ending raced this one: 409.
        again = _replay(
            db, actor, type(row), key=row.idempotency_key, request_hash=row.request_hash, who=who
        )
        if again is not None:
            return again
        raise NoticeConflict("This notice just changed; reload and try again.") from exc
    return row


def _notice(db: Session, actor: TenantContext, notice_id: Any) -> NoticeRecord:
    nid = _uuid(notice_id, "Notice")
    row = db.scalar(
        scope_to_company(select(NoticeRecord).where(NoticeRecord.id == nid), NoticeRecord, actor)
    )
    if row is None:
        raise NoticeNotFound("Notice not found in this company.")
    return row


def _events(db: Session, notice_ids: list[UUID]) -> list[NoticeEvent]:
    if not notice_ids:
        return []
    return list(
        db.scalars(
            select(NoticeEvent)
            .where(NoticeEvent.notice_id.in_(notice_ids))
            .order_by(NoticeEvent.seq)
        )
    )


def _status(events: list[NoticeEvent]) -> str:
    kinds = {e.kind for e in events}
    for end in TERMINAL_EVENTS:
        if end.value in kinds:
            return end.value
    return "mailed" if NoticeEventKind.MAILED.value in kinds else "prepared"


# ----------------------------------------------------------------- writes


def prepare_notice(
    db: Session,
    actor: TenantContext,
    *,
    job_id: Any,
    party_id: Any,
    kind: Any,
    method: Any,
    subject: Any,
    reference: Any = None,
    idempotency_key: Any,
) -> NoticeRecord:
    """Record a notice or letter to a current party on the job, copying their address."""
    require_permission(db, actor, NOTICES_MANAGE)
    key = _checked_key(idempotency_key)
    kind_value = _choice(kind, NoticeKind, "kind")
    method_value = _choice(method, NoticeMethod, "method")
    subject_value = _text(subject, "Subject", max_len=160, required=True)
    reference_value = _text(reference, "Reference", max_len=80)
    pid = _uuid(party_id, "Party")

    job = _company_job(db, actor, job_id, lock=True)
    request_hash = _request_hash(
        "notice.prepared",
        {
            "job_id": job.id, "party_id": pid, "kind": kind_value, "method": method_value,
            "subject": subject_value, "reference": reference_value,
        },
    )
    replayed = _replay(
        db, actor, NoticeRecord, key=key, request_hash=request_hash, who="prepared_by_user_id"
    )
    if replayed is not None:
        return replayed

    party = db.scalar(
        scope_to_company(select(JobParty).where(JobParty.id == pid), JobParty, actor)
    )
    if party is None or party.job_id != job.id:
        raise NoticeNotFound("Party not found on this job.")
    if party.withdrawn or _is_superseded(db, party):
        raise NoticeConflict("That party entry was changed or removed; reload and pick again.")
    if party.address_line1 is None:
        raise NoticeConflict(
            "This party has no mailing address. Add one to the party first."
        )

    row = _insert(
        db,
        actor,
        NoticeRecord(
            company_id=actor.company_id, job_id=job.id, party_id=party.id, kind=kind_value,
            method=method_value, subject=subject_value, reference=reference_value,
            recipient_role=party.role, recipient_name=party.name,
            address_line1=party.address_line1, address_line2=party.address_line2,
            city=party.city, state=party.state, postal_code=party.postal_code,
            idempotency_key=key, request_hash=request_hash, prepared_by_user_id=actor.user_id,
        ),
        who="prepared_by_user_id",
    )
    _audit(
        db, actor, "notice.prepared", row.id, job_id=str(job.id), party_id=str(party.id),
        kind=kind_value, method=method_value,
    )
    return row


def record_notice_event(
    db: Session,
    actor: TenantContext,
    *,
    notice_id: Any,
    kind: Any,
    happened_on: Any = None,
    tracking_number: Any = None,
    note: Any = None,
    idempotency_key: Any,
) -> NoticeEvent:
    """Record what happened to a notice: mailed, delivered, returned, cancelled or a note."""
    require_permission(db, actor, NOTICES_MANAGE)
    key = _checked_key(idempotency_key)
    event_kind = NoticeEventKind(_choice(kind, NoticeEventKind, "event"))
    note_value = _text(note, "Note", max_len=1000, required=event_kind in REASON_EVENTS)
    tracking = _text(tracking_number, "Tracking number", max_len=40)
    if tracking is not None:
        if event_kind is not NoticeEventKind.MAILED:
            raise NoticeError("A tracking number goes with the mailed entry.")
        if not _TRACKING.fullmatch(tracking):
            raise NoticeError("Tracking number can have only letters, digits, spaces and dashes.")
    if event_kind in DATED_EVENTS:
        label = {"mailed": "Mailed on", "delivered": "Delivered on", "returned": "Returned on"}
        day: date | None = _day(db, actor, happened_on, label[event_kind.value])
    elif happened_on not in (None, ""):
        raise NoticeError("Only mailed, delivered and returned entries take a date.")
    else:
        day = None

    notice = _notice(db, actor, notice_id)
    _company_job(db, actor, notice.job_id, lock=True)
    request_hash = _request_hash(
        "notice.event",
        {
            "notice_id": notice.id, "kind": event_kind.value,
            "happened_on": day.isoformat() if day else None, "tracking_number": tracking,
            "note": note_value,
        },
    )
    replayed = _replay(
        db, actor, NoticeEvent, key=key, request_hash=request_hash, who="actor_user_id"
    )
    if replayed is not None:
        return replayed

    history = _events(db, [notice.id])
    status = _status(history)
    mailed = next((e for e in history if e.kind == NoticeEventKind.MAILED.value), None)
    if event_kind is not NoticeEventKind.NOTE and status in {e.value for e in TERMINAL_EVENTS}:
        raise NoticeConflict(f"This notice is already {status}; add a note instead.")
    if event_kind is NoticeEventKind.MAILED and mailed is not None:
        raise NoticeConflict("This notice is already marked mailed.")
    if event_kind in (NoticeEventKind.DELIVERED, NoticeEventKind.RETURNED):
        if mailed is None:
            raise NoticeConflict("Mark the notice mailed first.")
        if day is not None and mailed.happened_on is not None and day < mailed.happened_on:
            raise NoticeError("That date is before the day it was mailed.")
    if event_kind is NoticeEventKind.CANCELLED and mailed is not None:
        raise NoticeConflict("It's already mailed. Record it as delivered or returned instead.")

    row = _insert(
        db,
        actor,
        NoticeEvent(
            company_id=actor.company_id, notice_id=notice.id, kind=event_kind.value,
            happened_on=day, tracking_number=tracking, note=note_value, idempotency_key=key,
            request_hash=request_hash, actor_user_id=actor.user_id,
        ),
        who="actor_user_id",
    )
    _audit(
        db, actor, f"notice.{event_kind.value}", notice.id, job_id=str(notice.job_id),
        event_id=str(row.id), happened_on=day.isoformat() if day else None,
    )
    return row


# ----------------------------------------------------------------- reads


def job_notices(db: Session, actor: TenantContext, *, job_id: Any) -> dict:
    """A job's notices, newest last, each with its derived status and history."""
    require_permission(db, actor, NOTICES_VIEW)
    job = _company_job(db, actor, job_id)
    notices = list(
        db.scalars(
            select(NoticeRecord)
            .where(NoticeRecord.company_id == actor.company_id, NoticeRecord.job_id == job.id)
            .order_by(NoticeRecord.seq)
        )
    )
    events = _events(db, [n.id for n in notices])
    by_notice: dict[UUID, list[NoticeEvent]] = {n.id: [] for n in notices}
    for e in events:
        by_notice[e.notice_id].append(e)
    names = _names(
        db, {n.prepared_by_user_id for n in notices} | {e.actor_user_id for e in events}
    )
    granted = effective_permissions(db, actor)
    out = []
    for n in notices:
        history = by_notice[n.id]
        mailed = next((e for e in history if e.kind == NoticeEventKind.MAILED.value), None)
        out.append(
            {
                "id": n.id,
                "kind": n.kind,
                "method": n.method,
                "subject": n.subject,
                "reference": n.reference,
                "status": _status(history),
                "recipient": {
                    "party_id": n.party_id,
                    "role": n.recipient_role,
                    "name": n.recipient_name,
                    "address_line1": n.address_line1,
                    "address_line2": n.address_line2,
                    "city": n.city,
                    "state": n.state,
                    "postal_code": n.postal_code,
                },
                "mailed_on": mailed.happened_on if mailed else None,
                "tracking_number": mailed.tracking_number if mailed else None,
                "prepared_by": names.get(n.prepared_by_user_id, ""),
                "prepared_at": n.created_at,
                "events": [
                    {
                        "id": e.id,
                        "kind": e.kind,
                        "happened_on": e.happened_on,
                        "tracking_number": e.tracking_number,
                        "note": e.note,
                        "recorded_by": names.get(e.actor_user_id, ""),
                        "recorded_at": e.created_at,
                    }
                    for e in history
                ],
            }
        )
    return {"job_id": job.id, "notices": out, "can_manage": NOTICES_MANAGE in granted}
