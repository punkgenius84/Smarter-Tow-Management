"""Dispatch step 2 tests: customers, contacts, jobs, job vehicles, append-only job history.

Run against migrated PostgreSQL (as ``stm_app`` in CI), so the CHECKs, composite foreign
keys, the append-only trigger and the runtime role's privileges are all exercised.
"""

import os
import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from app.authz import PermissionDenied, provision_company_roles, sync_permission_catalog
from app.job_models import Customer, Job, JobEvent, JobVehicle
from app.jobs import (
    IdempotencyConflict,
    JobConflict,
    JobError,
    _request_hash,
    add_customer_contact,
    add_job_note,
    create_customer,
    create_job,
    get_job,
    get_job_vehicle,
    job_history,
    list_customer_contacts,
    list_customers,
    list_jobs,
    set_job_vehicle,
    update_job_details,
)
from app.models import AuditEvent, Company, CompanyMembership, MembershipRole, Role, User
from app.tenant import TenantContext, load_active_membership

VALID_VIN = "1M8GDM9AXKP042788"  # textbook VIN with check digit X
BAD_CHECK_VIN = "1M8GDM9A1KP042788"


@pytest.fixture
def catalog(db: Session) -> None:
    sync_permission_catalog(db)


def company(db: Session, slug: str) -> Company:
    c = Company(name=slug.title(), slug=slug)
    db.add(c)
    db.flush()
    provision_company_roles(db, company_id=c.id, actor_user_id=None)
    return c


def member(db: Session, c: Company, email: str, *roles: str) -> CompanyMembership:
    u = User(email=email, display_name=email.split("@")[0])
    db.add(u)
    db.flush()
    m = CompanyMembership(company_id=c.id, user_id=u.id, status="active")
    db.add(m)
    db.flush()
    for key in roles:
        role = db.scalar(select(Role).where(Role.company_id == c.id, Role.key == key))
        db.add(MembershipRole(company_id=c.id, membership_id=m.id, role_id=role.id))
    db.flush()
    return m


def ctx(db: Session, m: CompanyMembership) -> TenantContext:
    return load_active_membership(db, user_id=m.user_id, company_id=m.company_id)


@pytest.fixture
def shop(db: Session, catalog):
    a = company(db, "a-towing")
    return {
        "company": a,
        "dispatcher": ctx(db, member(db, a, "disp@a.test", "dispatcher")),
        "driver": ctx(db, member(db, a, "drv@a.test", "driver")),
        "billing": ctx(db, member(db, a, "bill@a.test", "billing")),
    }


def tow(db, actor, **overrides):
    params = {
        "source": "phone",
        "service_type": "tow",
        "tow_authority": "consent",
        "pickup_address": "100 Main St, Ocala, FL",
    }
    params.update(overrides)
    return create_job(db, actor, **params)


def events(db, job) -> list[str]:
    return list(
        db.scalars(
            select(JobEvent.event_type).where(JobEvent.job_id == job.id).order_by(JobEvent.seq)
        )
    )


# ------------------------------------------------------------------ customers


def test_create_customer_normalizes_contacts_and_audits_without_pii(db: Session, shop) -> None:
    d = shop["dispatcher"]
    c = create_customer(
        db,
        d,
        customer_type="individual",
        display_name="  Pat Driver ",
        contacts=[
            {"kind": "phone", "value": "(352) 555-0142", "sms_consent": True},
            {"kind": "email", "value": " Pat@Example.COM "},
        ],
    )
    assert c.display_name == "Pat Driver"
    values = [x.value for x in list_customer_contacts(db, d, customer_id=c.id)]
    assert values == ["pat@example.com", "+13525550142"]  # by kind, then value
    audit = db.scalar(select(AuditEvent).where(AuditEvent.target_id == str(c.id)))
    assert audit.action == "customer.created"
    assert audit.details == {"customer_type": "individual", "contact_count": 2}


@pytest.mark.parametrize(
    "contact",
    [
        {"kind": "phone", "value": "555-0142"},  # too short
        {"kind": "phone", "value": "(052) 555-0142"},  # NANP area code can't start with 0
        {"kind": "email", "value": "not-an-email"},
        {"kind": "email", "value": "x@y.test", "sms_consent": True},
        {"kind": "fax", "value": "3525550142"},
    ],
)
def test_bad_contacts_rejected(db: Session, shop, contact) -> None:
    with pytest.raises(JobError):
        create_customer(
            db, shop["dispatcher"], customer_type="individual", display_name="X", contacts=[contact]
        )


def test_duplicate_contact_rejected(db: Session, shop) -> None:
    d = shop["dispatcher"]
    c = create_customer(db, d, customer_type="commercial", display_name="Acme Fleet")
    add_customer_contact(db, d, customer_id=c.id, kind="phone", value="352-555-0100")
    with pytest.raises(JobError, match="already"):
        add_customer_contact(db, d, customer_id=c.id, kind="phone", value="+1 352 555 0100")


def test_customer_permissions(db: Session, shop) -> None:
    create_customer(db, shop["dispatcher"], customer_type="motor_club", display_name="Club")
    assert [c.display_name for c in list_customers(db, shop["billing"])] == ["Club"]
    with pytest.raises(PermissionDenied):
        create_customer(db, shop["billing"], customer_type="individual", display_name="Nope")
    with pytest.raises(PermissionDenied):
        list_customers(db, shop["driver"])


def test_customer_search_escapes_wildcards(db: Session, shop) -> None:
    d = shop["dispatcher"]
    for name in ("100% Towing", "Bob's Body Shop"):
        create_customer(db, d, customer_type="commercial", display_name=name)
    assert [c.display_name for c in list_customers(db, d, search="%")] == ["100% Towing"]
    assert [c.display_name for c in list_customers(db, d, search="bob")] == ["Bob's Body Shop"]


def test_other_companys_customer_is_not_found(db: Session, shop) -> None:
    b = company(db, "b-towing")
    b_disp = ctx(db, member(db, b, "disp@b.test", "dispatcher"))
    theirs = create_customer(db, b_disp, customer_type="individual", display_name="Theirs")
    d = shop["dispatcher"]
    with pytest.raises(JobError, match="not found"):
        add_customer_contact(db, d, customer_id=theirs.id, kind="email", value="a@b.test")
    with pytest.raises(JobError, match="not found"):
        tow(db, d, customer_id=theirs.id)
    assert list_customers(db, d) == []


# ------------------------------------------------------------------ jobs


def test_create_job_numbers_per_company_and_writes_created_event(db: Session, shop) -> None:
    d = shop["dispatcher"]
    j1, j2 = tow(db, d), tow(db, d, service_type="jump_start", tow_authority=None)
    assert (j1.number, j2.number) == (1, 2)
    assert (j1.status, j1.version, j1.urgency) == ("new", 1, "standard")
    b = company(db, "b-towing")
    other = tow(db, ctx(db, member(db, b, "disp@b.test", "dispatcher")))
    assert other.number == 1  # numbering is per company
    (created,) = job_history(db, d, job_id=j1.id)
    assert created.event_type == "job_created"
    assert created.to_status == "new"
    assert created.actor_user_id == d.user_id
    assert created.payload["number"] == 1
    assert created.payload["job"]["pickup_address"] == "100 Main St, Ocala, FL"


def test_create_job_with_customer_vehicle_and_coordinates(db: Session, shop) -> None:
    d = shop["dispatcher"]
    cust = create_customer(db, d, customer_type="individual", display_name="Pat")
    job = tow(
        db,
        d,
        customer_id=cust.id,
        billing_customer_id=cust.id,
        pickup_lat=29.187199,
        pickup_lng="-82.140092",
        destination_address="Yard, 5 Industrial Rd",
        urgency="urgent",
        requested_for=datetime(2026, 12, 1, 9, 30, tzinfo=UTC),
        vehicle={
            "vin": VALID_VIN.lower(),
            "model_year": 2019,
            "make": "Ford",
            "plate": "abc 123",
            "plate_state": "fl",
            "drivable": False,
        },
    )
    assert job.pickup_lat == Decimal("29.187199")
    vehicle = get_job_vehicle(db, d, job_id=job.id)
    assert (vehicle.vin, vehicle.plate, vehicle.plate_state) == (VALID_VIN, "ABC123", "FL")
    assert vehicle.vin_check_digit_overridden is False
    assert events(db, job) == ["job_created", "vehicle_added"]


@pytest.mark.parametrize(
    "overrides, message",
    [
        ({"tow_authority": None}, "tow authority"),
        ({"service_type": "teleport"}, "Invalid service type"),
        ({"pickup_address": "   "}, "pickup_address is required"),
        ({"pickup_lat": 29.1}, "together"),
        ({"pickup_lat": 91, "pickup_lng": 0}, "between -90 and 90"),
        ({"requested_for": datetime(2026, 12, 1, 9, 30)}, "timezone-aware"),
        ({"vehicle": {"vin": "1M8GDM9AXKP04278"}}, "17 letters"),
        ({"vehicle": {"vin": "1M8GDM9AXKP04278O"}}, "17 letters"),
        ({"vehicle": {"vin": BAD_CHECK_VIN}}, "check digit"),
        ({"vehicle": {"model_year": 1850}}, "model_year"),
        ({"vehicle": {"clearance_inches": 70}}, "Unknown vehicle field"),
        ({"color": "red"}, "Unknown job field"),
    ],
)
def test_invalid_jobs_rejected(db: Session, shop, overrides, message) -> None:
    with pytest.raises(JobError, match=message):
        tow(db, shop["dispatcher"], **overrides)
    assert db.scalar(select(Job.id).where(Job.company_id == shop["company"].id)) is None


def test_unverified_vin_can_be_confirmed_and_is_flagged(db: Session, shop) -> None:
    job = tow(db, shop["dispatcher"], vehicle={"vin": BAD_CHECK_VIN, "allow_unverified_vin": True})
    vehicle = get_job_vehicle(db, shop["dispatcher"], job_id=job.id)
    assert (vehicle.vin, vehicle.vin_check_digit_overridden) == (BAD_CHECK_VIN, True)


def test_job_permissions(db: Session, shop) -> None:
    job = tow(db, shop["dispatcher"])
    for actor in (shop["driver"], shop["billing"]):
        with pytest.raises(PermissionDenied):
            tow(db, actor)
        if actor is shop["driver"]:  # billing reads the board (jobs.view_all) to invoice
            with pytest.raises(PermissionDenied):
                list_jobs(db, actor)
        with pytest.raises(PermissionDenied):
            update_job_details(
                db, actor, job_id=job.id, expected_version=1, changes={"pickup_notes": "x"}
            )


def test_other_companys_job_is_not_found(db: Session, shop) -> None:
    b = company(db, "b-towing")
    theirs = tow(db, ctx(db, member(db, b, "disp@b.test", "dispatcher")))
    d = shop["dispatcher"]
    with pytest.raises(JobError, match="not found"):
        get_job(db, d, job_id=theirs.id)
    with pytest.raises(JobError, match="not found"):
        update_job_details(
            db, d, job_id=theirs.id, expected_version=1, changes={"pickup_notes": "x"}
        )
    with pytest.raises(JobError, match="not found"):
        add_job_note(db, d, job_id=theirs.id, note="peek")
    with pytest.raises(JobError, match="not found"):
        job_history(db, d, job_id=theirs.id)
    assert list_jobs(db, d) == []


def test_list_jobs_filters_by_status_newest_first(db: Session, shop) -> None:
    d = shop["dispatcher"]
    tow(db, d), tow(db, d)
    assert [j.number for j in list_jobs(db, d)] == [2, 1]
    assert list_jobs(db, d, statuses=["completed"]) == []
    with pytest.raises(JobError):
        list_jobs(db, d, statuses=["bogus"])


# ------------------------------------------------------------------ idempotency


def test_same_key_same_request_returns_original_job(db: Session, shop) -> None:
    d = shop["dispatcher"]
    first = tow(db, d, idempotency_key="call-2026-0001")
    again = tow(db, d, idempotency_key="call-2026-0001")
    assert again.id == first.id
    assert db.scalar(select(Job.id).where(Job.number == 2, Job.company_id == d.company_id)) is None
    assert events(db, first) == ["job_created"]


def test_same_key_different_request_is_a_conflict(db: Session, shop) -> None:
    d = shop["dispatcher"]
    tow(db, d, idempotency_key="call-2026-0002")
    with pytest.raises(IdempotencyConflict):
        tow(db, d, idempotency_key="call-2026-0002", pickup_address="Somewhere else")


def test_same_key_different_actor_is_a_conflict(db: Session, shop) -> None:
    other = ctx(db, member(db, shop["company"], "disp2@a.test", "dispatcher"))
    tow(db, shop["dispatcher"], idempotency_key="call-2026-0003")
    with pytest.raises(IdempotencyConflict):
        tow(db, other, idempotency_key="call-2026-0003")


def test_rejected_request_does_not_consume_the_key(db: Session, shop) -> None:
    d = shop["dispatcher"]
    with pytest.raises(JobError):
        tow(db, d, idempotency_key="call-2026-0004", tow_authority=None)
    job = tow(db, d, idempotency_key="call-2026-0004")
    assert job.number == 1


def test_keys_are_per_company(db: Session, shop) -> None:
    b = company(db, "b-towing")
    tow(db, shop["dispatcher"], idempotency_key="shared-key-123")
    theirs = tow(
        db, ctx(db, member(db, b, "disp@b.test", "dispatcher")), idempotency_key="shared-key-123"
    )
    assert theirs.company_id == b.id


def test_request_hash_is_canonical() -> None:
    a = _request_hash("create_job", {"b": 1, "a": Decimal("1.50")})
    assert a == _request_hash("create_job", {"a": Decimal("1.50"), "b": 1})
    assert a != _request_hash("create_job", {"a": Decimal("1.5"), "b": 1})
    assert a != _request_hash("other_op", {"a": Decimal("1.50"), "b": 1})


# ------------------------------------------------------------------ corrections


def test_correction_records_old_and_new_and_bumps_version(db: Session, shop) -> None:
    d = shop["dispatcher"]
    job = tow(db, d)
    updated = update_job_details(
        db,
        d,
        job_id=job.id,
        expected_version=1,
        changes={"pickup_address": "200 Main St, Ocala, FL", "pickup_notes": "gate code 42"},
    )
    assert (updated.version, updated.pickup_address) == (2, "200 Main St, Ocala, FL")
    correction = job_history(db, d, job_id=job.id)[-1]
    assert correction.event_type == "details_corrected"
    assert correction.payload["changes"] == {
        "pickup_address": {"old": "100 Main St, Ocala, FL", "new": "200 Main St, Ocala, FL"},
        "pickup_notes": {"old": None, "new": "gate code 42"},
    }
    # The original facts survive in the creation event.
    assert job_history(db, d, job_id=job.id)[0].payload["job"]["pickup_address"] == (
        "100 Main St, Ocala, FL"
    )


def test_noop_correction_writes_nothing(db: Session, shop) -> None:
    d = shop["dispatcher"]
    job = tow(db, d)
    same = update_job_details(
        db,
        d,
        job_id=job.id,
        expected_version=1,
        changes={"pickup_address": " 100 Main St, Ocala, FL "},
    )
    assert same.version == 1
    assert events(db, job) == ["job_created"]


def test_stale_version_is_a_conflict(db: Session, shop) -> None:
    d = shop["dispatcher"]
    job = tow(db, d)
    update_job_details(db, d, job_id=job.id, expected_version=1, changes={"urgency": "urgent"})
    with pytest.raises(JobConflict):
        update_job_details(
            db, d, job_id=job.id, expected_version=1, changes={"pickup_notes": "late"}
        )


def test_correction_rechecks_whole_job(db: Session, shop) -> None:
    d = shop["dispatcher"]
    job = tow(db, d, service_type="lockout", tow_authority=None)
    with pytest.raises(JobError, match="tow authority"):
        update_job_details(
            db, d, job_id=job.id, expected_version=1, changes={"service_type": "tow"}
        )
    ok = update_job_details(
        db,
        d,
        job_id=job.id,
        expected_version=1,
        changes={"service_type": "tow", "tow_authority": "consent"},
    )
    assert ok.version == 2


def test_reason_required_after_dispatch_and_closed_jobs_locked(db: Session, shop) -> None:
    d = shop["dispatcher"]
    job = tow(db, d)
    # Status transitions arrive in step 3; set states directly to test the guards.
    db.execute(text("UPDATE jobs SET status = 'en_route' WHERE id = :j"), {"j": job.id})
    db.expire_all()
    with pytest.raises(JobError, match="reason is required"):
        update_job_details(
            db, d, job_id=job.id, expected_version=1, changes={"destination_address": "Other yard"}
        )
    fixed = update_job_details(
        db,
        d,
        job_id=job.id,
        expected_version=1,
        changes={"destination_address": "Other yard"},
        reason="Customer changed destination",
    )
    assert job_history(db, d, job_id=job.id)[-1].payload["reason"] == (
        "Customer changed destination"
    )
    db.execute(text("UPDATE jobs SET status = 'completed' WHERE id = :j"), {"j": job.id})
    db.expire_all()
    with pytest.raises(JobError, match="closed"):
        update_job_details(
            db,
            d,
            job_id=job.id,
            expected_version=fixed.version,
            changes={"pickup_notes": "x"},
            reason="late edit",
        )


def test_vehicle_add_then_correct(db: Session, shop) -> None:
    d = shop["dispatcher"]
    job = tow(db, d)
    set_job_vehicle(
        db,
        d,
        job_id=job.id,
        expected_version=1,
        vehicle={"make": "Mazda", "model": "6", "color": "Blue"},
    )
    v = set_job_vehicle(
        db, d, job_id=job.id, expected_version=2, vehicle={"color": "Gray", "vin": VALID_VIN}
    )
    assert (v.make, v.color, v.vin) == ("Mazda", "Gray", VALID_VIN)
    history = job_history(db, d, job_id=job.id)
    assert [e.event_type for e in history] == ["job_created", "vehicle_added", "vehicle_corrected"]
    assert history[-1].payload["changes"]["color"] == {"old": "Blue", "new": "Gray"}
    assert get_job(db, d, job_id=job.id).version == 3
    with pytest.raises(JobConflict):
        set_job_vehicle(db, d, job_id=job.id, expected_version=2, vehicle={"color": "Red"})


def test_notes_append_without_bumping_version(db: Session, shop) -> None:
    d = shop["dispatcher"]
    job = tow(db, d)
    add_job_note(db, d, job_id=job.id, note="Customer waiting inside the store.")
    assert get_job(db, d, job_id=job.id).version == 1
    assert job_history(db, d, job_id=job.id)[-1].payload == {
        "note": "Customer waiting inside the store."
    }
    with pytest.raises(JobError):
        add_job_note(db, d, job_id=job.id, note="  ")


# ------------------------------------------------------------------ database guarantees


def test_job_events_are_append_only(db: Session, shop) -> None:
    job = tow(db, shop["dispatcher"])
    with pytest.raises(DBAPIError, match="append-only|permission denied"):
        with db.begin_nested():
            db.execute(
                text("UPDATE job_events SET payload = '{}' WHERE job_id = :j"), {"j": job.id}
            )
    with pytest.raises(DBAPIError, match="append-only|permission denied"):
        with db.begin_nested():
            db.execute(text("DELETE FROM job_events WHERE job_id = :j"), {"j": job.id})


def test_composite_fks_block_cross_company_rows(db: Session, shop) -> None:
    b = company(db, "b-towing")
    b_disp = ctx(db, member(db, b, "disp@b.test", "dispatcher"))
    theirs = create_customer(db, b_disp, customer_type="individual", display_name="Theirs")
    their_job = tow(db, b_disp)
    a_id = shop["company"].id
    raw_rows = [
        (
            Job,
            dict(
                company_id=a_id,
                number=99,
                source="phone",
                service_type="lockout",
                pickup_address="x",
                customer_id=theirs.id,
            ),
        ),
        (JobVehicle, dict(company_id=a_id, job_id=their_job.id)),
        (JobEvent, dict(company_id=a_id, job_id=their_job.id, event_type="note_added")),
    ]
    for model, values in raw_rows:
        with pytest.raises(IntegrityError, match="fk_"):
            with db.begin_nested():
                db.add(model(id=uuid.uuid4(), **values))
                db.flush()


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE jobs SET status = 'on_hold' WHERE id = :j",  # on hold needs held_from_status
        "UPDATE jobs SET held_from_status = 'new' WHERE id = :j",  # ...and only while on hold
        "UPDATE jobs SET status = 'on_hold', held_from_status = 'completed' WHERE id = :j",
        "UPDATE jobs SET tow_authority = NULL WHERE id = :j",
        "UPDATE jobs SET pickup_lat = 1 WHERE id = :j",
    ],
)
def test_job_checks_enforced_by_database(db: Session, shop, sql) -> None:
    job = tow(db, shop["dispatcher"])
    with pytest.raises(IntegrityError, match="ck_job_"):
        with db.begin_nested():
            db.execute(text(sql), {"j": job.id})
    ok = "UPDATE jobs SET status = 'on_hold', held_from_status = 'en_route' WHERE id = :j"
    db.execute(text(ok), {"j": job.id})


def test_customer_rows_belong_to_company(db: Session, shop) -> None:
    c = create_customer(db, shop["dispatcher"], customer_type="agency", display_name="FHP")
    assert db.get(Customer, c.id).company_id == shop["company"].id
    with pytest.raises(IntegrityError, match="ck_contact_phone_e164"):
        with db.begin_nested():
            db.execute(
                text(
                    "INSERT INTO customer_contacts (id, company_id, customer_id, kind, value) "
                    "VALUES (gen_random_uuid(), :co, :cu, 'phone', '3525550142')"
                ),
                {"co": shop["company"].id, "cu": c.id},
            )


def test_unknown_user_reference_rejected(db: Session, shop) -> None:
    job = tow(db, shop["dispatcher"])
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.add(
                JobEvent(
                    company_id=job.company_id,
                    job_id=job.id,
                    event_type="note_added",
                    actor_user_id=uuid.uuid4(),
                )
            )
            db.flush()
    assert db.get(User, shop["dispatcher"].user_id) is not None
    assert db.scalar(select(CompanyMembership.id).limit(1)) is not None


ADMIN_URL = os.getenv("STM_DB_ADMIN_URL")


@pytest.mark.skipif(not os.getenv("STM_EXPECT_APP_ROLE"), reason="runtime-role CI only")
def test_runtime_role_cannot_modify_job_history(db: Session) -> None:
    """Privilege layer: grant leaves the app role SELECT/INSERT only on job_events."""
    for privilege in ("SELECT", "INSERT"):
        assert db.scalar(
            text("SELECT has_table_privilege(current_user, 'job_events', :p)"), {"p": privilege}
        )
    for privilege in ("UPDATE", "DELETE", "TRUNCATE"):
        assert not db.scalar(
            text("SELECT has_table_privilege(current_user, 'job_events', :p)"), {"p": privilege}
        ), privilege


@pytest.mark.skipif(not ADMIN_URL, reason="STM_DB_ADMIN_URL required")
@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE job_events SET payload = '{}'",
        "DELETE FROM job_events",
        "TRUNCATE job_events CASCADE",
    ],
)
def test_trigger_blocks_history_changes_even_for_admins(sql: str) -> None:
    """Trigger layer: holds even for a role with full privileges (always rolled back)."""
    engine = create_engine(ADMIN_URL)
    try:
        with engine.connect() as conn, conn.begin():
            # Row-level triggers only fire on existing rows: create one inside this
            # (rolled-back) transaction so the test doesn't depend on leftover data.
            ids = {"c": uuid.uuid4(), "j": uuid.uuid4()}
            conn.execute(
                text("INSERT INTO companies (id, name, slug) VALUES (:c, 'Trigger', :slug)"),
                {**ids, "slug": f"trigger-{ids['c'].hex[:12]}"},
            )
            conn.execute(
                text(
                    "INSERT INTO jobs (id, company_id, number, source, service_type, "
                    "pickup_address) VALUES (:j, :c, 1, 'phone', 'lockout', 'x')"
                ),
                ids,
            )
            conn.execute(
                text(
                    "INSERT INTO job_events (id, company_id, job_id, event_type) "
                    "VALUES (gen_random_uuid(), :c, :j, 'job_created')"
                ),
                ids,
            )
            with pytest.raises(DBAPIError, match="job_events is append-only"):
                conn.execute(
                    text(f"{sql} WHERE job_id = :j" if "TRUNCATE" not in sql else sql), ids
                )
    finally:
        engine.dispose()
