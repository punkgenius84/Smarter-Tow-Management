"""Impound lot (Milestone 5) and parties on a call (issue #67)."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Query, status

from app import impound
from app.api.deps import DB, Reader, Writer
from app.api.schemas import In, Out

router = APIRouter(prefix="/api/v1/companies/{company_id}", tags=["impound"])
CREATED = status.HTTP_201_CREATED


class ImpoundListRowOut(Out):
    id: UUID
    job_id: UUID
    job_number: int
    vehicle: dict[str, Any]
    location: str
    intake_at: datetime
    days_held: int
    active_holds: int
    released_at: datetime | None


class HoldOut(Out):
    id: UUID
    hold_kind: str | None
    reason: str | None
    requested_by: str | None
    reference: str | None
    placed_by: str
    placed_at: datetime
    active: bool
    lifted_at: datetime | None
    lifted_by: str | None
    lift_reason: str | None


class ImpoundEventOut(Out):
    id: UUID
    kind: str
    details: dict[str, Any]
    by: str
    at: datetime


class PartyOut(Out):
    id: UUID
    role: str
    name: str
    address_line1: str | None
    address_line2: str | None
    city: str | None
    state: str | None
    postal_code: str | None
    phone: str | None
    email: str | None
    source: str
    has_mailing_address: bool
    recorded_by: str
    recorded_at: datetime
    changed: bool


class StorageOut(Out):
    daily_rate_minor: int
    days: int
    total_minor: int


class ImpoundDetailOut(Out):
    id: UUID
    job_id: UUID
    job_number: int | None
    vehicle: dict[str, Any]
    intake_location: str
    location: str
    condition_notes: str | None
    keys_present: bool | None
    intake_by: str
    intake_at: datetime
    days_held: int
    released_at: datetime | None
    released: dict[str, Any] | None
    holds: list[HoldOut]
    events: list[ImpoundEventOut]
    parties: list[PartyOut]
    can_manage: bool
    can_release: bool
    bill_status: str
    bill_balance_minor: int | None
    storage: StorageOut | None


class JobImpoundOut(Out):
    impound_id: UUID | None


class IntakeIn(In):
    location: str
    condition_notes: str | None = None
    keys_present: bool | None = None


class MoveIn(In):
    location: str
    note: str | None = None


class HoldIn(In):
    kind: str
    reason: str
    requested_by: str | None = None
    reference: str | None = None


class LiftIn(In):
    reason: str


class NoteIn(In):
    note: str


class ReleaseIn(In):
    released_to_name: str
    released_to_role: str
    id_checked: bool
    note: str | None = None
    unpaid_acknowledged: bool = False


class PartyIn(In):
    role: str
    name: str
    source: str
    address_line1: str | None = None
    address_line2: str | None = None
    city: str | None = None
    state: str | None = None
    postal_code: str | None = None
    phone: str | None = None
    email: str | None = None


class PartyChangeIn(PartyIn):
    change_reason: str


class WithdrawIn(In):
    reason: str


def _detail(db, actor, impound_id: UUID) -> dict:
    return impound.impound_detail(db, actor, impound_id=impound_id)


@router.get("/impounds", response_model=list[ImpoundListRowOut])
def list_impounds(
    actor: Reader, db: DB, state: str = Query("in_custody", pattern="^(in_custody|released|all)$")
):
    return impound.list_impounds(db, actor, state=state)


@router.get("/impounds/{impound_id}", response_model=ImpoundDetailOut)
def get_impound(impound_id: UUID, actor: Reader, db: DB):
    return _detail(db, actor, impound_id)


@router.get("/jobs/{job_id}/impound", response_model=JobImpoundOut)
def job_impound(job_id: UUID, actor: Reader, db: DB):
    return {"impound_id": impound.impound_for_job(db, actor, job_id=job_id)}


@router.post("/jobs/{job_id}/impound", response_model=ImpoundDetailOut, status_code=CREATED)
def take_into_impound(job_id: UUID, body: IntakeIn, actor: Writer, db: DB):
    record = impound.take_into_impound(db, actor, job_id=job_id, **body.model_dump())
    db.commit()
    return _detail(db, actor, record.id)


@router.post("/impounds/{impound_id}/move", response_model=ImpoundDetailOut)
def move_vehicle(impound_id: UUID, body: MoveIn, actor: Writer, db: DB):
    impound.move_vehicle(db, actor, impound_id=impound_id, **body.model_dump())
    db.commit()
    return _detail(db, actor, impound_id)


@router.post("/impounds/{impound_id}/holds", response_model=ImpoundDetailOut, status_code=CREATED)
def place_hold(impound_id: UUID, body: HoldIn, actor: Writer, db: DB):
    impound.place_hold(db, actor, impound_id=impound_id, **body.model_dump())
    db.commit()
    return _detail(db, actor, impound_id)


@router.post("/impounds/{impound_id}/holds/{hold_id}/lift", response_model=ImpoundDetailOut)
def lift_hold(impound_id: UUID, hold_id: UUID, body: LiftIn, actor: Writer, db: DB):
    impound.lift_hold(db, actor, impound_id=impound_id, hold_id=hold_id, reason=body.reason)
    db.commit()
    return _detail(db, actor, impound_id)


@router.post("/impounds/{impound_id}/notes", response_model=ImpoundDetailOut, status_code=CREATED)
def add_note(impound_id: UUID, body: NoteIn, actor: Writer, db: DB):
    impound.add_note(db, actor, impound_id=impound_id, note=body.note)
    db.commit()
    return _detail(db, actor, impound_id)


@router.post("/impounds/{impound_id}/release", response_model=ImpoundDetailOut)
def release_vehicle(impound_id: UUID, body: ReleaseIn, actor: Writer, db: DB):
    impound.release_vehicle(db, actor, impound_id=impound_id, **body.model_dump())
    db.commit()
    return _detail(db, actor, impound_id)


@router.get("/jobs/{job_id}/parties", response_model=list[PartyOut])
def list_parties(job_id: UUID, actor: Reader, db: DB):
    return impound.current_parties(db, actor, job_id=job_id)


@router.post("/jobs/{job_id}/parties", response_model=list[PartyOut], status_code=CREATED)
def add_party(job_id: UUID, body: PartyIn, actor: Writer, db: DB):
    impound.add_party(db, actor, job_id=job_id, **body.model_dump())
    db.commit()
    return impound.current_parties(db, actor, job_id=job_id)


@router.post("/parties/{party_id}/change", response_model=list[PartyOut])
def change_party(party_id: UUID, body: PartyChangeIn, actor: Writer, db: DB):
    row = impound.change_party(db, actor, party_id=party_id, **body.model_dump())
    db.commit()
    return impound.current_parties(db, actor, job_id=row.job_id)


@router.post("/parties/{party_id}/withdraw", response_model=list[PartyOut])
def withdraw_party(party_id: UUID, body: WithdrawIn, actor: Writer, db: DB):
    row = impound.withdraw_party(db, actor, party_id=party_id, reason=body.reason)
    db.commit()
    return impound.current_parties(db, actor, job_id=row.job_id)
