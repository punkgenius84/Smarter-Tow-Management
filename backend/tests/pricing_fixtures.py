"""Shared pricing test fixtures.

**Fictitious test data, not anyone's prices.** ``OWNER_TOW_RULES`` is a $125.00 hookup
including 5 loaded miles, then $7.00 per loaded mile, billed exactly to the decimal (an
early figure used for the D8 examples). Big Jay's real, owner-confirmed rates ($5.00/mi and
more) are the company rate sheet ``app/rate_sheets/big_jays.json``, tested in
``tests/test_company_pricing.py``. Nothing in the app seeds or assumes this fixture.
"""

from datetime import UTC, datetime, time
from decimal import Decimal

from sqlalchemy import select

from app.auth import password_hash
from app.job_pricing import accept_quote, create_schedule_draft, publish_schedule, send_estimate
from app.models import CompanyMembership
from app.price_approval import PinApproval
from app.pricing.model import (
    AppliesWhen,
    Computation,
    Layer,
    QtyRounding,
    QuantityRule,
    RateRule,
    ScheduleVersion,
    TimeWindow,
)
from app.pricing.snapshot import encode_schedule_definition
from app.pricing_models import PriceApprovalPin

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
    return publish_schedule(db, actor, version_id=draft.id, approval=approve(db, actor))


TEST_PIN = "482916"
_TEST_PIN_HASH = password_hash.hash(TEST_PIN)


def approve(db, actor, pin: str = TEST_PIN) -> PinApproval:
    """Give ``actor`` the test price-approval PIN (if they have none) and approve as them.

    Inserts the hash directly (no account password needed in tests); the real path is
    ``app.price_approval.set_approval_pin``.
    """
    membership = db.scalar(
        select(CompanyMembership).where(
            CompanyMembership.company_id == actor.company_id,
            CompanyMembership.user_id == actor.user_id,
        )
    )
    if (
        db.scalar(select(PriceApprovalPin).where(PriceApprovalPin.membership_id == membership.id))
        is None
    ):
        db.add(
            PriceApprovalPin(
                company_id=actor.company_id, membership_id=membership.id, pin_hash=_TEST_PIN_HASH
            )
        )
        db.flush()
    return PinApproval(actor.user_id, pin)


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


def day_night_tow_rules():
    """A fictitious two-window tow schedule for time-window tests ($125 day, $175 night).

    Not owner rates: it exists only to prove that a quote follows its rate window.
    """
    day = TimeWindow(name="day", start=time(7, 0), end=time(19, 0))
    night = TimeWindow(name="night", start=time(19, 0), end=time(7, 0))
    schedule = ScheduleVersion(
        layer=Layer.COMPANY_BASE,
        schedule_id="fixture",
        version_id="fixture",
        version=1,
        currency="USD",
        rules=(
            RateRule(
                id="hookup_day",
                charge_code="hookup",
                computation=Computation.FLAT,
                amount=Decimal("125.00"),
                applies_when=AppliesWhen(time_windows=frozenset({"day"})),
            ),
            RateRule(
                id="hookup_night",
                charge_code="hookup",
                computation=Computation.FLAT,
                amount=Decimal("175.00"),
                applies_when=AppliesWhen(time_windows=frozenset({"night"})),
            ),
        ),
        time_windows=(day, night),
    )
    encoded = encode_schedule_definition(schedule)
    return encoded["rules"], encoded["time_windows"]
