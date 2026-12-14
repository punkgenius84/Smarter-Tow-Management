"""Synthetic demo data for a freshly bootstrapped company (development and test only).

``python -m app.demo_seed --company <slug> --as <owner email>`` gives a new company enough
to walk the whole dispatch workflow in the web app without hand-made API calls:

- two trucks (a light rollback with a winch and a medium wheel-lift);
- a driver profile on the acting owner's own membership, so one person can play both
  dispatcher and driver (there is no other user yet);
- two synthetic customers with ``555-01xx`` phone numbers (a range reserved for fiction);
- a **draft** of the neutral ``sample_starter`` rate sheet. The owner sets an approval PIN
  and publishes it in the app, which is part of what the walkthrough tests.

Safety:

- **Development and test only.** It refuses unless ``APP_ENV`` is ``development`` or
  ``test``, so it can't run against staging, production or the Azure PoC (``staging``).
- **Fail closed.** It refuses if the company already has any truck, driver, customer or
  rate schedule. It never adds to, changes or repairs existing data.
- **The normal services only:** every row is created through the same service functions the
  API uses (permission checks, validation, audit events), as the named owner.
- **One transaction.** A failure leaves nothing behind.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config_check import app_env
from app.fleet import create_driver_profile, create_truck
from app.fleet_models import Driver, Truck
from app.job_models import Customer
from app.jobs import create_customer
from app.models import Company, CompanyMembership, User, normalize_email
from app.pricing_models import RateScheduleVersion
from app.rate_sheets import apply_rate_sheet
from app.tenant import TenantContext, load_active_membership

ALLOWED_ENVIRONMENTS = frozenset({"development", "test"})
RATE_SHEET = "sample_starter"

TRUCKS = (
    dict(
        unit_number="D-101", truck_class="light", body_type="rollback", has_winch=True,
        has_dollies=True, low_clearance_capable=True, max_tow_weight_lbs=10000,
    ),
    dict(
        unit_number="D-201", truck_class="medium", body_type="wheel_lift", has_winch=True,
        has_go_jacks=True, max_tow_weight_lbs=16000,
    ),
)
CUSTOMERS = (
    dict(
        customer_type="individual", display_name="Sample Customer (Jordan Demo)",
        contacts=[{"kind": "phone", "value": "+13525550101", "label": "mobile"}],
    ),
    dict(
        customer_type="commercial", display_name="Sample Fleet Co. (demo account)",
        contacts=[{"kind": "phone", "value": "+13525550102", "label": "dispatch"}],
    ),
)


class DemoSeedRefused(RuntimeError):
    """The environment or the company's current state doesn't allow seeding."""


@dataclass(frozen=True)
class DemoSeedResult:
    truck_ids: list[UUID]
    driver_id: UUID
    customer_ids: list[UUID]
    rate_schedule_id: UUID


def _refuse_unless_allowed_env(env: str | None = None) -> None:
    current = env if env is not None else app_env()
    if current not in ALLOWED_ENVIRONMENTS:
        raise DemoSeedRefused(
            f"Demo data is only for development and test (APP_ENV is {current!r})."
        )


def _owner_context(db: Session, *, company_slug: str, owner_email: str) -> TenantContext:
    company = db.scalar(select(Company).where(Company.slug == company_slug.strip()))
    user = db.scalar(select(User).where(User.email == normalize_email(owner_email)))
    membership = (
        company
        and user
        and db.scalar(
            select(CompanyMembership).where(
                CompanyMembership.company_id == company.id,
                CompanyMembership.user_id == user.id,
            )
        )
    )
    if not membership:
        raise DemoSeedRefused("No such company, user or membership.")
    return load_active_membership(db, user_id=user.id, company_id=company.id)


def _refuse_unless_empty(db: Session, actor: TenantContext) -> None:
    for model, label in (
        (Truck, "trucks"),
        (Driver, "drivers"),
        (Customer, "customers"),
        (RateScheduleVersion, "rate schedules"),
    ):
        count = db.scalar(
            select(func.count()).select_from(model).where(model.company_id == actor.company_id)
        )
        if count:
            raise DemoSeedRefused(f"The company already has {label}; demo data is not added.")


def seed_demo_company(
    db: Session,
    *,
    company_slug: str,
    owner_email: str,
    env: str | None = None,
    now: datetime | None = None,
) -> DemoSeedResult:
    """Create the demo rows as the named member. The caller commits."""
    _refuse_unless_allowed_env(env)
    actor = _owner_context(db, company_slug=company_slug, owner_email=owner_email)
    _refuse_unless_empty(db, actor)
    trucks = [create_truck(db, actor, **spec) for spec in TRUCKS]
    driver = create_driver_profile(
        db, actor, membership_id=actor.membership_id, license_class="E",
        can_operate_light=True, can_operate_medium=True,
    )
    customers = [create_customer(db, actor, **spec) for spec in CUSTOMERS]
    schedule = apply_rate_sheet(
        db, actor, name=RATE_SHEET, effective_from=now or datetime.now(UTC), publish=False
    )
    return DemoSeedResult(
        truck_ids=[t.id for t in trucks],
        driver_id=driver.id,
        customer_ids=[c.id for c in customers],
        rate_schedule_id=schedule.id,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.demo_seed",
        description="Add synthetic demo data to a new company (development/test only).",
    )
    parser.add_argument("--company", required=True, help="Company slug")
    parser.add_argument("--as", dest="email", required=True, help="Owner's email")
    args = parser.parse_args(argv)
    from app.db import SessionLocal  # imported late so --help needs no database

    with SessionLocal() as db:
        try:
            result = seed_demo_company(db, company_slug=args.company, owner_email=args.email)
            db.commit()
        except DemoSeedRefused as exc:
            db.rollback()
            print(f"Refused: {exc}", file=sys.stderr)
            return 2
        except BaseException:
            db.rollback()
            raise
    print("Added demo data: 2 trucks, your driver profile, 2 sample customers,")
    print(f"and a draft rate schedule ({RATE_SHEET}, id {result.rate_schedule_id}).")
    print("Next, in the app: set your approval PIN, then publish the draft rate schedule.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
