"""Company rate sheets (dispatch step 5c): named, company-specific starting schedules.

A rate sheet is a JSON file in this package holding one company's agreed rates in the
pricing engine's rule format (``big_jays.json``: Big Jay's, owner-confirmed 2026-11-29).
It is **not** a platform default. Nothing applies it automatically. ``apply_rate_sheet``
drafts it as a schedule for exactly one company, as a named user with
``pricing.schedule.edit_draft``, and the draft takes effect only when published. After
that, rates are changed per charge item (``job_pricing.revise_schedule_item``) without code
changes, and each change is a new, immutable published version.

Command line (an explicit, audited action for one company)::

    python -m app.rate_sheets apply big_jays --company <slug> --as <user email> \\
        --effective-from 2026-12-01T00:00:00-05:00 [--publish]
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from importlib import resources
from typing import Any

from sqlalchemy.orm import Session

from app.job_pricing import create_schedule_draft, publish_schedule
from app.jobs import JobError
from app.pricing_models import RateScheduleVersion
from app.tenant import TenantContext

_NAME = re.compile(r"^[a-z][a-z0-9_]{0,40}$")


def available_rate_sheets() -> list[str]:
    return sorted(
        entry.name.removesuffix(".json")
        for entry in resources.files(__package__).iterdir()
        if entry.name.endswith(".json")
    )


def load_rate_sheet(name: str) -> dict[str, Any]:
    if not isinstance(name, str) or not _NAME.match(name) or name not in available_rate_sheets():
        raise JobError(f"Unknown rate sheet {name!r}; available: {available_rate_sheets()}.")
    sheet = json.loads(resources.files(__package__).joinpath(f"{name}.json").read_text("utf-8"))
    if sheet.get("name") != name:
        raise JobError(f"Rate sheet {name} is mislabelled ({sheet.get('name')!r}).")
    return sheet


def public_rate_sheets() -> list[dict[str, Any]]:
    """Sheets marked ``"public": true``: neutral starting points any company may draft from.

    A company's own sheet (``big_jays``) is never public: offering it to other companies
    would disclose that company's prices.
    """
    sheets = []
    for name in available_rate_sheets():
        sheet = load_rate_sheet(name)
        if sheet.get("public") is True:
            sheets.append(
                {
                    "name": name,
                    "title": sheet["title"],
                    "schedule_key": sheet["schedule_key"],
                    "service_types": sheet["service_types"],
                    "notes": sheet.get("notes", ""),
                }
            )
    return sheets


def draft_from_public_sheet(
    db: Session, actor: TenantContext, *, name: str, effective_from: datetime
) -> RateScheduleVersion:
    """Draft a public sheet as the actor's company's schedule (published separately)."""
    if name not in {sheet["name"] for sheet in public_rate_sheets()}:
        raise JobError(f"Rate sheet {name!r} is not available as a starting point.")
    return apply_rate_sheet(db, actor, name=name, effective_from=effective_from)


def apply_rate_sheet(
    db: Session,
    actor: TenantContext,
    *,
    name: str,
    effective_from: datetime,
    publish: bool = False,
    approval: Any = None,
) -> RateScheduleVersion:
    """Draft (and optionally publish) a rate sheet as the actor's company's schedule.

    Publishing needs a manager/owner PIN approval (``PinApproval``), like any publish.

    Permission checks, validation, versioning and audit events are the schedule service's
    (``create_schedule_draft`` / ``publish_schedule``); a sheet gets no special path.
    """
    sheet = load_rate_sheet(name)
    draft = create_schedule_draft(
        db,
        actor,
        schedule_key=sheet["schedule_key"],
        service_types=sheet["service_types"],
        effective_from=effective_from,
        rules=sheet["rules"],
        time_windows=sheet.get("time_windows", []),
    )
    if not publish:
        return draft
    return publish_schedule(db, actor, version_id=draft.id, approval=approval)


__all__ = ["apply_rate_sheet", "available_rate_sheets", "load_rate_sheet"]
