"""Shared pricing test fixtures.

The first company's standard tow schedule (owner input, docs/PRICING_ENGINE.md §6, D8):
$125.00 hookup including the first 5 loaded miles, then $7.00 per loaded mile beyond 5,
billed exactly to the decimal. **Test data only**: nothing in the app seeds or assumes it,
and there are deliberately no roadside rates here (owner direction, 2026-11-29).
"""

from datetime import UTC, datetime
from decimal import Decimal

from app.job_pricing import accept_quote, create_schedule_draft, publish_schedule, send_estimate
from app.pricing.model import (
    Computation,
    Layer,
    QtyRounding,
    QuantityRule,
    RateRule,
    ScheduleVersion,
)
from app.pricing.snapshot import encode_schedule_definition

OWNER_TOW_RULES = encode_schedule_definition(
    ScheduleVersion(
        layer=Layer.COMPANY_BASE,
        schedule_id="fixture",
        version_id="fixture",
        version=1,
        currency="USD",
        rules=(
            RateRule(
                id="hookup",
                charge_code="hookup",
                computation=Computation.FLAT,
                amount=Decimal("125.00"),
                description="Hookup, includes the first 5 loaded miles",
            ),
            RateRule(
                id="loaded_miles",
                charge_code="loaded_mile",
                computation=Computation.PER_UNIT_WITH_INCLUDED,
                rate=Decimal("7.00"),
                quantity_key="loaded_miles",
                included_qty=Decimal("5"),
                quantity=QuantityRule(rounding=QtyRounding.NONE),
                description="Per loaded mile beyond 5, exact decimals (D8)",
            ),
        ),
    )
)["rules"]

EPOCH = datetime(2026, 1, 1, tzinfo=UTC)


def publish_owner_tow_schedule(db, actor, *, key="standard-tow", effective_from=EPOCH):
    draft = create_schedule_draft(
        db,
        actor,
        schedule_key=key,
        service_types=["tow"],
        effective_from=effective_from,
        rules=OWNER_TOW_RULES,
    )
    return publish_schedule(db, actor, version_id=draft.id)


def quote_job(db, actor, job, *, miles="7.30"):
    """Send an estimate and accept it (a ``new`` tow job ends up ``quoted``)."""
    estimate = send_estimate(
        db, actor, job_id=job.id, loaded_miles=miles, loaded_miles_source="dispatcher_entered"
    )
    db.refresh(job)
    quote = accept_quote(
        db, actor, job_id=job.id, estimate_id=estimate.id, expected_version=job.version
    )
    db.refresh(job)
    return estimate, quote
