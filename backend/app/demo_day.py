"""A made-up day of calls for testing (development and test only).

``python -m app.demo_day --company <slug> --as <owner email>`` fills a demo company with
calls in every state, so each screen has something on it: new, quoted and on-hold calls,
one call per driver on the road, finished calls that are invoiced and unpaid, partly paid
or paid, a motor-club account with several open invoices (for its statement), a cancelled
call, an unable-to-service call, a call back-entered from the paper run sheet, and an
impounded vehicle with an unpaid hold.

Safety, as ``app.demo_seed``:

- **Development and test only** (``APP_ENV`` ``development`` or ``test``).
- **Fail closed:** it refuses if the company already has any job, and it needs a published
  rate schedule (set your approval PIN and publish the demo schedule in the app first).
- **The normal services only,** as the named owner, with their permission checks,
  validation and audit events. Everything is synthetic: ``555-01xx`` phone numbers and
  ``example.com`` addresses.
- **One transaction.** A failure leaves nothing behind.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.assignments import assign_job
from app.demo_seed import DemoSeedRefused, _owner_context, _refuse_unless_allowed_env
from app.fleet import set_duty_status
from app.fleet_models import Driver, Truck
from app.fleet_upkeep import company_today
from app.impound import place_hold, take_into_impound
from app.job_invoicing import (
    issue_invoice,
    record_deadhead_miles,
    record_driver_report,
    record_odometer_reading,
)
from app.job_models import Job, JobStatus
from app.job_pricing import PricingUnavailable, accept_quote, send_estimate
from app.jobs import change_job_status, create_customer, create_job, get_job
from app.models import CompanyMembership
from app.payments import job_payments, record_payment
from app.pricing_models import RateScheduleVersion
from app.tenant import TenantContext, load_active_membership

CLUB = dict(
    customer_type="motor_club", display_name="Sunshine Motor Club (demo)",
    contacts=[{"kind": "email", "value": "claims@sunshine-club.example.com"},
              {"kind": "phone", "value": "+13525550120", "label": "claims line"}],
)
PEOPLE = [
    ("Alex Rivera (demo)", "+13525550131"), ("Bea Thompson (demo)", "+13525550132"),
    ("Carlos Nguyen (demo)", "+13525550133"), ("Dana Brooks (demo)", "+13525550134"),
    ("Eli Watson (demo)", "+13525550135"), ("Faye Morgan (demo)", "+13525550136"),
]
CARS = [
    dict(model_year=2014, make="Mazda", model="6", color="Red", plate="DMO1001", plate_state="FL",
         vehicle_class="light", weight_lbs=3600, low_clearance=False),
    dict(model_year=2019, make="Ford", model="F-150", color="White", plate="DMO1002",
         plate_state="FL",
         vehicle_class="light", weight_lbs=3600, low_clearance=False),
    dict(model_year=2017, make="Toyota", model="Camry", color="Silver", plate="DMO1003",
         plate_state="FL",
         vehicle_class="light", weight_lbs=3600, low_clearance=False),
    dict(model_year=2021, make="Honda", model="Civic", color="Blue", plate="DMO1004",
         plate_state="FL",
         vehicle_class="light", weight_lbs=3600, low_clearance=False),
    dict(model_year=2012, make="Chevrolet", model="Malibu", color="Black", plate="DMO1005",
         plate_state="FL",
         vehicle_class="light", weight_lbs=3600, low_clearance=False),
    dict(model_year=2016, make="Nissan", model="Altima", color="Gray", plate="DMO1006",
         plate_state="FL",
         vehicle_class="light", weight_lbs=3600, low_clearance=False),
]
PICKUPS = [
    "2100 SW College Rd, Ocala, FL", "3500 E Silver Springs Blvd, Ocala, FL",
    "1800 NE Jacksonville Rd, Ocala, FL", "4400 SW 60th Ave, Ocala, FL",
    "201 SE 3rd St, Ocala, FL", "9500 S US Hwy 441, Belleview, FL",
]
DROP = "Demo Towing yard, 1200 NW 10th St, Ocala, FL"


@dataclass
class DemoDayResult:
    jobs: dict[str, int] = field(default_factory=dict)  # label -> job number
    skipped: list[str] = field(default_factory=list)


class _Day:
    def __init__(self, db: Session, owner: TenantContext, drivers: list[tuple[Driver, Any]],
                 trucks: list[Truck]) -> None:
        self.db, self.owner, self.drivers, self.trucks = db, owner, drivers, trucks
        self.n = 0
        self.keys = 0

    def key(self, kind: str) -> str:
        self.keys += 1
        return f"demo-day-{kind}-{self.keys:04d}"

    def version(self, job: Job) -> int:
        return get_job(self.db, self.owner, job_id=job.id).version

    def move(self, actor: TenantContext, job: Job, to: str, reason: str | None = None) -> None:
        change_job_status(self.db, actor, job_id=job.id, expected_version=self.version(job),
                          to_status=to, reason=reason)

    def call(self, service: str = "tow", *, customer: UUID | None = None,
             billing: UUID | None = None, **extra: Any) -> Job:
        i = self.n % len(PEOPLE)
        self.n += 1
        person = create_customer(
            self.db, self.owner, customer_type="individual", display_name=PEOPLE[i][0],
            contacts=[{"kind": "phone", "value": PEOPLE[i][1], "label": "mobile"}],
        ) if customer is None else None
        towing = service == "tow"
        return create_job(
            self.db, self.owner, source=extra.pop("source", "phone"), service_type=service,
            pickup_address=PICKUPS[i], destination_address=DROP if towing else None,
            tow_authority="consent" if towing else None,
            customer_id=customer or (person.id if person else None),
            billing_customer_id=billing, vehicle=dict(CARS[i]), **extra,
        )

    def quote(self, job: Job, miles: str = "6.4") -> None:
        towing = job.service_type == "tow"
        entered = {"source": "dispatcher_entered"}
        estimate = send_estimate(
            self.db, self.owner, job_id=job.id,
            loaded_miles=miles if towing else None,
            loaded_miles_source="dispatcher_entered" if towing else None,
            measurements=(
                {"deadhead_miles": {"value": "4.0", **entered}} if towing
                else {"service_distance_miles": {"value": "5.0", **entered}}
            ),
        )
        accept_quote(self.db, self.owner, job_id=job.id, estimate_id=estimate.id,
                     expected_version=self.version(job))

    def assign(self, job: Job, which: int = 0) -> TenantContext:
        driver, actor = self.drivers[which]
        assign_job(self.db, self.owner, job_id=job.id, driver_id=driver.id,
                   truck_id=self.trucks[which % len(self.trucks)].id)
        return actor

    def drive(self, job: Job, actor: TenantContext, last: str, *, towing: bool = True) -> None:
        self.move(self.owner, job, "dispatched")
        steps = (["accepted", "en_route", "on_scene", "loaded", "en_route_to_dest", "at_dest"]
                 if towing else ["accepted", "en_route", "on_scene"])
        reading = 41200.0 + self.n * 100
        for step in steps:
            self.move(actor, job, step)
            if towing and step == "on_scene":
                for kind in ("winch_feet", "skates_dollies"):
                    record_driver_report(self.db, actor, job_id=job.id, kind=kind, value="0",
                                         report_method="driver_app")
            if towing and step == "at_dest":
                record_deadhead_miles(self.db, self.owner, job_id=job.id, miles="4.0",
                                      source="dispatcher_entered")
            if towing and step in ("loaded", "at_dest"):
                value = reading + (6.4 if step == "at_dest" else 0)
                record_odometer_reading(self.db, actor, job_id=job.id, stage=step,
                                        reading=f"{value:.1f}")
            if step == last:
                return
        if last == "completed":
            self.move(actor, job, "completed")

    def finish(self, job: Job, *, towing: bool = True) -> None:
        actor = self.assign(job)
        self.drive(job, actor, "completed", towing=towing)
        issue_invoice(self.db, self.owner, job_id=job.id, expected_version=self.version(job),
                      miles_source="odometer" if towing else None,
                      idempotency_key=self.key("invoice"))

    def pay(self, job: Job, amount: str, method: str, days_ago: int = 0, **extra: Any) -> None:
        today = company_today(self.db, self.owner.company_id)
        record_payment(self.db, self.owner, job_id=job.id, amount=amount, method=method,
                       received_on=(today - timedelta(days=days_ago)).isoformat(),
                       idempotency_key=self.key("pay"), **extra)


def _drivers(db: Session, owner: TenantContext) -> list[tuple[Driver, TenantContext]]:
    found = []
    for driver, user_id in db.execute(
        select(Driver, CompanyMembership.user_id)
        .join(CompanyMembership, CompanyMembership.id == Driver.membership_id)
        .where(Driver.company_id == owner.company_id, CompanyMembership.status == "active")
        .order_by(Driver.created_at)
    ):
        actor = load_active_membership(db, user_id=user_id, company_id=owner.company_id)
        set_duty_status(db, actor, driver_id=driver.id, status="on_duty")
        found.append((driver, actor))
    return found


def seed_demo_day(
    db: Session, *, company_slug: str, owner_email: str, env: str | None = None,
    now: datetime | None = None,
) -> DemoDayResult:
    """Create the demo calls as the named owner. The caller commits."""
    _refuse_unless_allowed_env(env)
    owner = _owner_context(db, company_slug=company_slug, owner_email=owner_email)
    if db.scalar(select(func.count()).select_from(Job).where(Job.company_id == owner.company_id)):
        raise DemoSeedRefused("The company already has calls; the demo day is not added.")
    if not db.scalar(select(func.count()).select_from(RateScheduleVersion).where(
        RateScheduleVersion.company_id == owner.company_id,
        RateScheduleVersion.status == "published",
    )):
        raise DemoSeedRefused("Publish a rate schedule first (set your approval PIN, then "
                              "publish the demo schedule in the app).")
    trucks = list(db.scalars(select(Truck).where(Truck.company_id == owner.company_id)
                             .order_by(Truck.unit_number)))
    drivers = _drivers(db, owner)
    if not trucks or not drivers:
        raise DemoSeedRefused("The company needs a truck and a driver (run app.demo_seed first).")

    day = _Day(db, owner, drivers, trucks)
    out = DemoDayResult()
    club = create_customer(db, owner, **CLUB)

    def keep(label: str, job: Job) -> None:
        out.jobs[label] = job.number

    # Finished work first, one at a time, so a driver and truck are free for each.
    for label, billing in (("Club tow, unpaid", club.id), ("Club tow, partly paid", club.id),
                           ("Club tow, unpaid (second)", club.id)):
        job = day.call(billing=billing, source="motor_club")
        day.quote(job)
        day.finish(job)
        keep(label, job)
    day.pay(_job(db, owner, out.jobs["Club tow, partly paid"]), "50.00", "motor_club",
            days_ago=1, reference="Club claim DEMO-7781")
    paid = day.call()
    day.quote(paid)
    day.finish(paid)
    day.pay(paid, _balance_text(db, owner, paid), "cash")
    keep("Tow, paid in cash", paid)

    attempt = db.begin_nested()  # a schedule without jump-start rates leaves nothing behind
    try:
        jump = day.call("jump_start")
        day.quote(jump)
        day.finish(jump, towing=False)
        day.pay(jump, _balance_text(db, owner, jump), "card_terminal",
                reference="Approval DEMO-2210")
        keep("Jump start, paid by card", jump)
        attempt.commit()
    except PricingUnavailable as exc:
        attempt.rollback()
        out.skipped.append(f"Jump start ({exc})")

    paper = day.call(received_at=(now or datetime.now(UTC)) - timedelta(hours=20),
                     paper_ref="RS-DEMO-01")
    day.quote(paper)
    day.finish(paper)
    keep("Paper run-sheet call, unpaid", paper)

    lot = day.call(customer=None)
    day.quote(lot)
    day.finish(lot)
    record = take_into_impound(db, owner, job_id=lot.id, location="Row A, space 3",
                               condition_notes="Scratch on rear bumper (demo)", keys_present=True)
    place_hold(db, owner, impound_id=record.id, kind="unpaid", reason="Tow bill not paid (demo)")
    keep("Impounded, unpaid hold", lot)

    cancelled = day.call()
    day.move(owner, cancelled, "cancelled", reason="Customer got a ride (demo)")
    keep("Cancelled", cancelled)

    gone = day.call()
    day.quote(gone)
    actor = day.assign(gone)
    day.move(owner, gone, "dispatched")
    for step in ("accepted", "en_route", "on_scene"):
        day.move(actor, gone, step)
    day.move(actor, gone, "unable_to_service", reason="Vehicle not at the location (demo)")
    keep("Unable to service", gone)

    # Open work: one call per driver on the road, then waiting calls.
    on_road = day.call()
    day.quote(on_road)
    day.drive(on_road, day.assign(on_road, 0), "en_route")
    keep("On the way to pick up", on_road)
    if len(drivers) > 1:
        loaded = day.call(billing=club.id, source="motor_club")
        day.quote(loaded)
        day.drive(loaded, day.assign(loaded, 1), "loaded")
        keep("Loaded, heading to the yard", loaded)
    quoted = day.call()
    day.quote(quoted)
    keep("Quoted, waiting to dispatch", quoted)
    fresh = day.call("lockout")
    keep("New lockout, not priced yet", fresh)
    held = day.call()
    day.move(owner, held, JobStatus.ON_HOLD.value, reason="Waiting on the owner's callback (demo)")
    keep("On hold", held)
    return out


def _job(db: Session, owner: TenantContext, number: int) -> Job:
    return db.scalar(select(Job).where(Job.company_id == owner.company_id, Job.number == number))


def _balance_text(db: Session, owner: TenantContext, job: Job) -> str:
    return f"{job_payments(db, owner, job_id=job.id)['balance_minor'] / 100:.2f}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.demo_day",
        description="Add a made-up day of calls to a demo company (development/test only).",
    )
    parser.add_argument("--company", required=True, help="Company slug")
    parser.add_argument("--as", dest="email", required=True, help="Owner's email")
    args = parser.parse_args(argv)
    from app.db import SessionLocal  # imported late so --help needs no database

    with SessionLocal() as db:
        try:
            result = seed_demo_day(db, company_slug=args.company, owner_email=args.email)
            db.commit()
        except DemoSeedRefused as exc:
            db.rollback()
            print(f"Refused: {exc}", file=sys.stderr)
            return 2
        except BaseException:
            db.rollback()
            raise
    print(f"Added {len(result.jobs)} demo calls:")
    for label, number in result.jobs.items():
        print(f"  #{number}  {label}")
    for note in result.skipped:
        print(f"  skipped: {note}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
