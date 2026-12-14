"""Company staff: the member directory (invitations are added separately)."""

from __future__ import annotations

from fastapi import APIRouter

from app import members
from app.api.deps import DB, Reader
from app.api.schemas import MemberOut

router = APIRouter(prefix="/api/v1/companies/{company_id}", tags=["company: team"])


@router.get("/members", response_model=list[MemberOut])
def list_members(actor: Reader, db: DB):
    return members.list_members(db, actor)
