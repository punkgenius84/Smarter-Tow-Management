"""Dispatch HTTP API (step 6A) against migrated PostgreSQL, through real sessions.

Each user signs in with the real login flow (pre-auth CSRF → login cookie → CSRF token), so
these tests cover the session, tenant, CSRF/Origin and error-mapping layers end to end. The
domain rules themselves are tested service by service elsewhere.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import auth, totp
from app.auth import password_hash
from app.db import get_db
from app.main import app
from app.models import User
from app.rate_sheets import apply_rate_sheet
from tests.pricing_fixtures import EPOCH, TEST_PIN, approve, publish_owner_tow_schedule
from tests.test_assignments import KNOWN_CAR, Shop, catalog  # noqa: F401 - fixture

PASSWORD = "correct horse battery staple"
_HASH = password_hash.hash(PASSWORD)
ORIGIN = "https://testserver"


class Api:
    """One signed-in user's HTTP client, scoped to a company path."""

    def __init__(self, client: TestClient, csrf: str, company_id) -> None:
        self.client, self.csrf, self.base = client, csrf, f"/api/v1/companies/{company_id}"

    def _headers(self, csrf: bool) -> dict:
        return {"Origin": ORIGIN, "X-CSRF-Token": self.csrf} if csrf else {}

    def get(self, path: str, **kw):
        return self.client.get(self.base + path, **kw)

    def post(self, path: str, json=None, *, csrf: bool = True, base: str | None = None):
        return self.client.post((base or self.base) + path, json=json, headers=self._headers(csrf))

    def put(self, path: str, json=None, *, csrf: bool = True):
        return self.client.put(self.base + path, json=json, headers=self._headers(csrf))

    def patch(self, path: str, json=None, *, csrf: bool = True):
        return self.client.patch(self.base + path, json=json, headers=self._headers(csrf))

    def other_company(self, company_id) -> Api:
        return Api(self.client, self.csrf, company_id)


@pytest.fixture
def http(db: Session) -> Iterator[None]:
    def override_db():
        try:
            yield db
        finally:
            db.rollback()  # like closing a real request session: drop anything uncommitted

    app.dependency_overrides[get_db] = override_db
    auth.TRUSTED_ORIGINS = {ORIGIN}
    auth.COOKIE_SECURE = True
    auth.COOKIE_NAME = "__Host-stm_session"
    yield
    app.dependency_overrides.clear()


@pytest.fixture
def shop(db: Session, catalog) -> Shop:  # noqa: F811
    return Shop(db)


def enroll_mfa(db: Session, user_id) -> bytes:
    """Give a user a confirmed authenticator (the setup flow itself is tested in test_mfa)."""
    from app.mfa import _encrypt
    from app.models import UserTotp

    secret = totp.new_secret()
    row = db.get(UserTotp, user_id)
    if row is None:
        db.add(
            UserTotp(
                user_id=user_id,
                secret_ciphertext=_encrypt(user_id, secret),
                confirmed_at=func.now(),
            )
        )
    else:
        row.secret_ciphertext, row.confirmed_at = _encrypt(user_id, secret), func.now()
    db.flush()
    return secret


def sign_in(db: Session, actor) -> Api:
    """Real login. Company admins (who must use two-factor) also complete the second step
    with a real authenticator code, as the API requires."""
    from app.mfa import requires_mfa
    from app.models import UserTotp

    user = db.get(User, actor.user_id)
    user.password_hash = _HASH
    secret = None
    if requires_mfa(db, actor):
        row = db.get(UserTotp, user.id)
        secret = enroll_mfa(db, user.id) if row is None else None
        if row is not None:
            from app.mfa import _decrypt

            secret = _decrypt(user.id, row.secret_ciphertext)
            row.last_used_step = None  # allow a second sign-in within the same 30 seconds
    db.flush()
    client = TestClient(app, base_url=ORIGIN)
    preauth = client.get("/api/v1/auth/csrf").json()["csrf_token"]
    response = client.post(
        "/api/v1/auth/login",
        headers={"Origin": ORIGIN, "X-Pre-Auth-CSRF": preauth},
        json={"email": user.email, "password": PASSWORD},
    )
    assert response.status_code == 200, response.text
    csrf = response.json()["csrf_token"]
    if secret is not None:
        assert response.json()["mfa_required"] is True
        verified = client.post(
            "/api/v1/auth/mfa/verify",
            headers={"Origin": ORIGIN, "X-CSRF-Token": csrf},
            json={"code": totp.hotp(secret, totp.current_step())},
        )
        assert verified.status_code == 200, verified.text
        csrf = verified.json()["csrf_token"]
    return Api(client, csrf, actor.company_id)


def jid(response) -> str:
    assert response.status_code in (200, 201), response.text
    return response.json()["id"]


def version(api: Api, job_id: str) -> int:
    return api.get(f"/jobs/{job_id}").json()["version"]


def test_authenticated_user_lists_only_active_companies(http, db, shop) -> None:
    other = Shop(db, "b-towing")
    disp = sign_in(db, shop.disp)
    response = disp.client.get("/api/v1/auth/companies")
    assert response.status_code == 200, response.text
    companies = response.json()
    assert [row["company_id"] for row in companies] == [str(shop.company.id)]
    assert companies[0]["name"] == shop.company.name
    assert companies[0]["membership_id"]
    assert str(other.company.id) not in {row["company_id"] for row in companies}


def test_driver_list_includes_names_within_the_selected_company(http, db, shop) -> None:
    other = Shop(db, "b-towing")
    owner = sign_in(db, shop.owner)
    response = owner.get("/drivers")
    assert response.status_code == 200, response.text
    rows = response.json()
    expected = {
        str(driver.id): db.get(User, actor.user_id).display_name
        for driver, actor in zip(shop.drivers, shop.driver_ctx, strict=True)
    }
    assert {row["id"]: row["display_name"] for row in rows} == expected
    assert not ({str(driver.id) for driver in other.drivers} & {row["id"] for row in rows})


def test_driver_create_and_duty_responses_include_display_name(http, db, shop) -> None:
    owner = sign_in(db, shop.owner)
    expected_name = db.get(User, shop.billing.user_id).display_name
    created = owner.post("/drivers", {"membership_id": str(shop.billing.membership_id)})
    assert created.status_code == 201, created.text
    driver = created.json()
    assert driver["display_name"] == expected_name
    assert driver["membership_id"] == str(shop.billing.membership_id)

    changed = owner.post(f"/drivers/{driver['id']}/duty", {"status": "on_duty"})
    assert changed.status_code == 200, changed.text
    assert changed.json()["display_name"] == expected_name
    assert changed.json()["duty_status"] == "on_duty"


# ------------------------------------------------------------------ the security layers


def test_no_session_means_401(http, db, shop) -> None:
    anonymous = TestClient(app, base_url=ORIGIN)
    base = f"/api/v1/companies/{shop.company.id}"
    assert anonymous.get(base + "/jobs").status_code == 401
    assert anonymous.post(base + "/jobs", json={}, headers={"Origin": ORIGIN}).status_code == 401


def test_company_in_the_url_never_grants_access(http, db, shop, catalog) -> None:  # noqa: F811
    other = Shop(db, "b-towing")
    disp = sign_in(db, shop.disp)
    for company in (other.company.id, uuid.uuid4()):  # someone else's company, or none
        response = disp.other_company(company).get("/jobs")
        assert response.status_code == 403
        assert response.json() == {"detail": "Company access denied."}
    # Writes too, even with a valid CSRF token.
    response = disp.other_company(other.company.id).post(
        "/jobs", {"source": "phone", "service_type": "lockout", "pickup_address": "x"}
    )
    assert response.status_code == 403


def test_other_tenants_rows_are_not_found(http, db, shop, catalog) -> None:  # noqa: F811
    other = Shop(db, "b-towing")
    theirs = other.tow()
    disp = sign_in(db, shop.disp)
    for path in (
        f"/jobs/{theirs.id}",
        f"/jobs/{theirs.id}/history",
        f"/jobs/{theirs.id}/measurements",
    ):
        response = disp.get(path)
        assert response.status_code == 404, path
        assert response.json() == {"detail": "Job not found in this company."}
    response = disp.post(f"/jobs/{theirs.id}/notes", {"note": "hi"})
    assert response.status_code == 404
    response = disp.post(f"/trucks/{other.light.id}/status", {"status": "out_of_service"})
    assert response.status_code in (403, 404)  # dispatcher lacks fleet.manage, or not found


def test_mutations_need_csrf_and_a_trusted_origin(http, db, shop) -> None:
    disp = sign_in(db, shop.disp)
    body = {"source": "phone", "service_type": "lockout", "pickup_address": "1 Main"}
    assert disp.post("/jobs", body, csrf=False).status_code == 403
    bad_origin = disp.client.post(
        disp.base + "/jobs",
        json=body,
        headers={"Origin": "https://evil.example", "X-CSRF-Token": disp.csrf},
    )
    assert bad_origin.status_code == 403
    wrong_token = disp.client.post(
        disp.base + "/jobs", json=body, headers={"Origin": ORIGIN, "X-CSRF-Token": "nope"}
    )
    assert wrong_token.status_code == 403
    assert disp.post("/jobs", body).status_code == 201


def test_permissions_are_the_services(http, db, shop) -> None:
    driver = sign_in(db, shop.driver_ctx[0])
    response = driver.post(
        "/jobs", {"source": "phone", "service_type": "lockout", "pickup_address": "1 Main"}
    )
    assert response.status_code == 403
    assert "jobs.create" in response.json()["detail"]
    assert driver.get("/jobs").status_code == 403  # no jobs.view_all


def test_drivers_only_see_their_own_jobs(http, db, shop) -> None:
    from app.assignments import assign_job

    mine, other = shop.job(), shop.job()
    assign_job(db, shop.disp, job_id=mine.id, driver_id=shop.drivers[0].id, truck_id=shop.light.id)
    driver = sign_in(db, shop.driver_ctx[0])
    assert driver.get(f"/jobs/{mine.id}").status_code == 200
    assert driver.get(f"/jobs/{other.id}").status_code == 404
    assert [j["id"] for j in driver.get("/me/jobs").json()] == [str(mine.id)]


# ------------------------------------------------------------------ validation and errors


def test_request_validation(http, db, shop) -> None:
    disp = sign_in(db, shop.disp)
    job = jid(
        disp.post(
            "/jobs", {"source": "phone", "service_type": "lockout", "pickup_address": "1 Main"}
        )
    )
    # Unknown fields and JSON numbers for money/measurements are refused before any service.
    assert (
        disp.post(
            "/jobs",
            {"source": "phone", "service_type": "lockout", "pickup_address": "x", "is_admin": True},
        ).status_code
        == 422
    )
    response = disp.post(
        f"/jobs/{job}/price-preview",
        {"loaded_miles": 7.3, "loaded_miles_source": "dispatcher_entered"},
    )
    assert response.status_code == 422
    # A service-level validation error is a 422 with the service's message.
    response = disp.post(
        "/jobs", {"source": "carrier pigeon", "service_type": "lockout", "pickup_address": "x"}
    )
    assert response.status_code == 422 and "source" in response.json()["detail"]


def test_stale_version_is_409_and_rejections_carry_their_code(http, db, shop) -> None:
    disp = sign_in(db, shop.disp)
    job = jid(
        disp.post(
            "/jobs", {"source": "phone", "service_type": "lockout", "pickup_address": "1 Main"}
        )
    )
    stale = disp.patch(f"/jobs/{job}", {"expected_version": 99, "changes": {"pickup_notes": "x"}})
    assert stale.status_code == 409
    rejected = disp.post(
        f"/jobs/{job}/status", {"expected_version": version(disp, job), "to_status": "completed"}
    )
    assert rejected.status_code == 422
    assert rejected.json()["code"]  # a stable code for API clients


def test_assignment_rejection_lists_problems(http, db, shop) -> None:
    from app.fleet import set_duty_status

    set_duty_status(db, shop.driver_ctx[0], driver_id=shop.drivers[0].id, status="off_duty")
    disp = sign_in(db, shop.disp)
    job = jid(
        disp.post(
            "/jobs", {"source": "phone", "service_type": "lockout", "pickup_address": "1 Main"}
        )
    )
    response = disp.post(
        f"/jobs/{job}/assignment",
        {"driver_id": str(shop.drivers[0].id), "truck_id": str(shop.light.id)},
    )
    assert response.status_code == 422
    assert any("duty" in p for p in response.json()["problems"])
    assert disp.get(f"/jobs/{job}").json()["status"] == "new"  # nothing changed


def test_unassigned_drivers_cannot_act_and_no_double_assignment(http, db, shop) -> None:
    disp = sign_in(db, shop.disp)
    job = jid(
        disp.post(
            "/jobs", {"source": "phone", "service_type": "lockout", "pickup_address": "1 Main"}
        )
    )
    body = {"driver_id": str(shop.drivers[0].id), "truck_id": str(shop.light.id)}
    assert disp.post(f"/jobs/{job}/assignment", body).status_code == 201
    second = disp.post(
        f"/jobs/{job}/assignment",
        {"driver_id": str(shop.drivers[1].id), "truck_id": str(shop.light2.id)},
    )
    assert second.status_code in (409, 422), second.text
    # Another driver can't touch it, and can't learn its status or version by trying.
    other = sign_in(db, shop.driver_ctx[1])
    for path, body in (
        ("/status", {"expected_version": 1, "to_status": "accepted"}),
        ("/measurements/odometer", {"stage": "loaded", "reading": "5"}),
        (
            "/measurements/driver-reports",
            {"kind": "winch_feet", "value": "10", "report_method": "driver_app"},
        ),
    ):
        response = other.post(f"/jobs/{job}{path}", body)
        assert response.status_code == 404, (path, response.text)
        assert response.json() == {"detail": "Job not found in this company."}
    events = [e["event_type"] for e in disp.get(f"/jobs/{job}/history").json()]
    assert events.count("assignment_changed") == 1


def test_idempotent_job_intake_over_http(http, db, shop) -> None:
    disp = sign_in(db, shop.disp)
    body = {
        "source": "phone",
        "service_type": "lockout",
        "pickup_address": "1 Main",
        "idempotency_key": "intake-retry-001",
    }
    first, again = disp.post("/jobs", body), disp.post("/jobs", body)
    assert jid(first) == jid(again)
    history = disp.get(f"/jobs/{jid(first)}/history").json()
    assert "request_hash" not in history[0] and "idempotency_key" not in history[0]
    reused = disp.post("/jobs", {**body, "pickup_address": "2 Elm"})
    assert reused.status_code == 409  # same key, different request


def test_paper_back_entry_over_http(http, db, shop) -> None:
    """Issue #55: a paper call keeps its received time; it can be entered only once."""
    from datetime import UTC, datetime, timedelta

    disp = sign_in(db, shop.disp)
    received = (datetime.now(UTC) - timedelta(hours=3)).replace(microsecond=0)
    body = {
        "source": "phone",
        "service_type": "lockout",
        "pickup_address": "5 Outage Ave",
        "received_at": received.isoformat(),
        "paper_ref": "2026-12-01 A-07",
        "idempotency_key": "paper-http-0001",
    }
    first = disp.post("/jobs", body)
    assert first.status_code == 201, first.json()
    job = first.json()
    assert datetime.fromisoformat(job["received_at"]) == received
    assert datetime.fromisoformat(job["created_at"]) > received
    assert job["paper_ref"] == "2026-12-01 A-07"
    assert disp.post("/jobs", body).json()["id"] == job["id"]  # retry replays

    dup = disp.post("/jobs", {**body, "idempotency_key": "paper-http-0002"})
    assert dup.status_code == 409
    assert f"already entered as job #{job['number']}" in dup.json()["detail"]

    naive = disp.post("/jobs", {**body, "received_at": "2026-12-01T09:00:00", "paper_ref": "B-1"})
    assert naive.status_code == 422
    alone = disp.post("/jobs", {**body, "paper_ref": None, "idempotency_key": "paper-http-0003"})
    assert alone.status_code == 422

    edit = disp.patch(
        f"/jobs/{job['id']}",
        {"expected_version": job["version"], "changes": {"received_at": received.isoformat()}},
    )
    assert edit.status_code == 422
    live = disp.post(
        "/jobs", {"source": "phone", "service_type": "lockout", "pickup_address": "6 Live St"}
    ).json()
    assert live["received_at"] == live["created_at"] and live["paper_ref"] is None
    assert [j["id"] for j in disp.get("/jobs").json()][:2] == [live["id"], job["id"]]


def test_idempotent_customer_note_and_estimate_over_http(http, db, shop) -> None:
    """Issue #52: a retried POST returns the original record; a changed payload is 409."""
    publish_owner_tow_schedule(db, shop.owner)
    disp = sign_in(db, shop.disp)
    customer = {
        "customer_type": "individual",
        "display_name": "Pat Jones",
        "contacts": [{"kind": "phone", "value": "+13525550123"}],
        "idempotency_key": "customer-retry-001",
    }
    first, again = disp.post("/customers", customer), disp.post("/customers", customer)
    assert first.status_code == again.status_code == 201
    assert jid(first) == jid(again)
    assert "idempotency_key" not in first.json() and "request_hash" not in first.json()
    assert len(disp.get("/customers").json()) == 1
    assert disp.post("/customers", {**customer, "display_name": "Pat J"}).status_code == 409

    job = jid(
        disp.post(
            "/jobs",
            {
                "source": "phone",
                "service_type": "tow",
                "tow_authority": "consent",
                "pickup_address": "1 Main",
            },
        )
    )
    note = {"note": "Gate code 1234", "idempotency_key": "note-retry-001"}
    first, again = disp.post(f"/jobs/{job}/notes", note), disp.post(f"/jobs/{job}/notes", note)
    assert first.status_code == again.status_code == 201
    assert jid(first) == jid(again)
    notes = [e for e in disp.get(f"/jobs/{job}/history").json() if e["event_type"] == "note_added"]
    assert len(notes) == 1
    assert disp.post(f"/jobs/{job}/notes", {**note, "note": "Other"}).status_code == 409

    estimate = {
        "loaded_miles": "7.30",
        "loaded_miles_source": "dispatcher_entered",
        "idempotency_key": "estimate-retry-001",
    }
    first = disp.post(f"/jobs/{job}/estimates", estimate)
    again = disp.post(f"/jobs/{job}/estimates", estimate)
    assert first.status_code == again.status_code == 201
    assert jid(first) == jid(again)
    sent = [
        d for d in disp.get(f"/jobs/{job}/pricing").json() if d["document_type"] == "estimate_sent"
    ]
    assert len(sent) == 1
    changed = disp.post(f"/jobs/{job}/estimates", {**estimate, "loaded_miles": "9.00"})
    assert changed.status_code == 409
    preview_with_key = disp.post(f"/jobs/{job}/price-preview", {**estimate})
    assert preview_with_key.status_code == 422  # previews store nothing and take no key


# ------------------------------------------------------------------ the full workflow


def test_dispatch_to_invoice_over_http(http, db, shop) -> None:
    """Customer → job → rates → estimate → quote → assign → dispatch → driver steps and
    on-scene reports → deadhead → invoice with a PIN-approved discount."""
    apply_rate_sheet(
        db,
        shop.owner,
        name="big_jays",
        effective_from=EPOCH,
        publish=True,
        approval=approve(db, shop.owner),
    )
    approve(db, shop.owner)  # the owner holds the test PIN
    disp, driver, billing = (sign_in(db, a) for a in (shop.disp, shop.driver_ctx[0], shop.billing))
    customer = jid(
        disp.post(
            "/customers",
            {
                "customer_type": "individual",
                "display_name": "Pat Jones",
                "contacts": [{"kind": "phone", "value": "+13525550123"}],
            },
        )
    )
    job = jid(
        disp.post(
            "/jobs",
            {
                "source": "phone",
                "service_type": "tow",
                "tow_authority": "consent",
                "pickup_address": "1 Main St, Ocala",
                "customer_id": customer,
                "vehicle": dict(KNOWN_CAR),
            },
        )
    )
    estimate = jid(
        disp.post(
            f"/jobs/{job}/estimates",
            {
                "loaded_miles": "10",
                "loaded_miles_source": "dispatcher_entered",
                "measurements": {"deadhead_miles": {"value": "0", "source": "dispatcher_entered"}},
            },
        )
    )
    quote = disp.post(
        f"/jobs/{job}/quote", {"estimate_id": estimate, "expected_version": version(disp, job)}
    )
    assert quote.status_code == 201 and quote.json()["total_minor"] == 15000
    assert jid(
        disp.post(
            f"/jobs/{job}/assignment",
            {"driver_id": str(shop.drivers[0].id), "truck_id": str(shop.light.id)},
        )
    )
    assert (
        disp.post(
            f"/jobs/{job}/status",
            {"expected_version": version(disp, job), "to_status": "dispatched"},
        ).status_code
        == 200
    )
    eli = sign_in(db, shop.driver_ctx[1])
    stolen = eli.post(
        f"/jobs/{job}/status", {"expected_version": version(disp, job), "to_status": "accepted"}
    )
    assert stolen.status_code == 404  # DD1: only the assigned driver accepts
    stale = driver.post(f"/jobs/{job}/status", {"expected_version": 1, "to_status": "accepted"})
    assert stale.status_code == 409
    for actor, step in (
        (driver, "accepted"),
        (driver, "en_route"),
        (driver, "on_scene"),
    ):
        response = actor.post(
            f"/jobs/{job}/status", {"expected_version": version(disp, job), "to_status": step}
        )
        assert response.status_code == 200, (step, response.text)
    for kind, value in (("winch_feet", "101"), ("skates_dollies", "1")):
        assert jid(
            driver.post(
                f"/jobs/{job}/measurements/driver-reports",
                {"kind": kind, "value": value, "report_method": "driver_app"},
            )
        )
    driver.post(
        f"/jobs/{job}/status", {"expected_version": version(disp, job), "to_status": "loaded"}
    )
    assert jid(
        driver.post(f"/jobs/{job}/measurements/odometer", {"stage": "loaded", "reading": "1000"})
    )
    for step in ("en_route_to_dest", "at_dest"):
        driver.post(
            f"/jobs/{job}/status", {"expected_version": version(disp, job), "to_status": step}
        )
    assert jid(
        driver.post(f"/jobs/{job}/measurements/odometer", {"stage": "at_dest", "reading": "1012"})
    )
    assert jid(
        disp.post(
            f"/jobs/{job}/measurements/deadhead", {"miles": "100", "source": "routing_estimate"}
        )
    )
    done = driver.post(
        f"/jobs/{job}/status", {"expected_version": version(disp, job), "to_status": "completed"}
    )
    assert done.status_code == 200, done.text

    # A discount without a valid PIN approval is refused, and nothing is issued.
    bad = billing.post(
        f"/jobs/{job}/invoice",
        {
            "expected_version": version(disp, job),
            "miles_source": "odometer",
            "discount": {
                "percent": "10",
                "reason": "repeat customer",
                "approval": {"approver_user_id": str(shop.owner.user_id), "pin": "000000"},
            },
        },
    )
    assert bad.status_code == 403
    invoice = billing.post(
        f"/jobs/{job}/invoice",
        {
            "expected_version": version(disp, job),
            "miles_source": "odometer",
            "discount": {
                "percent": "10",
                "reason": "repeat customer",
                "approval": {"approver_user_id": str(shop.owner.user_id), "pin": TEST_PIN},
            },
        },
    )
    assert invoice.status_code == 201, invoice.text
    body = invoice.json()
    # 125 + 7×5 (12 actual loaded mi) + 170 deadhead + 285 winch + 35 skates = 650.00; −10%
    assert body["payload"]["totals"]["subtotal_minor"] == 65000
    assert body["total_minor"] == 58500
    assert body["payload"]["discount"]["approved_by_user_id"] == str(shop.owner.user_id)
    assert [s["document_type"] for s in billing.get(f"/jobs/{job}/pricing").json()] == [
        "estimate_sent",
        "quote_accepted",
        "invoice_issued",
    ]
    # Drivers only see active/queued jobs, so the finished job drops out of their view.
    assert driver.get(f"/jobs/{job}/measurements").status_code == 404
    measured = disp.get(f"/jobs/{job}/measurements")
    assert measured.status_code == 200, measured.text
    kinds = sorted(m["kind"] for m in measured.json())
    assert kinds == [
        "deadhead_miles",
        "odometer_at_dest",
        "odometer_loaded",
        "skates_dollies",
        "winch_feet",
    ]
    assert {m["value"] for m in measured.json()} >= {"101", "1", "1000", "1012", "100"}


def test_roadside_preview_and_unpriced_service(http, db, shop) -> None:
    apply_rate_sheet(
        db,
        shop.owner,
        name="big_jays",
        effective_from=EPOCH,
        publish=True,
        approval=approve(db, shop.owner),
    )
    disp = sign_in(db, shop.disp)
    job = jid(
        disp.post(
            "/jobs", {"source": "phone", "service_type": "jump_start", "pickup_address": "1 Main"}
        )
    )
    preview = disp.post(
        f"/jobs/{job}/price-preview",
        {
            "measurements": {
                "service_distance_miles": {"value": "12.5", "source": "routing_estimate"}
            }
        },
    )
    assert preview.status_code == 200
    assert preview.json()["total_minor"] == 9500
    assert {line["code"] for line in preview.json()["lines"]} == {"service_call", "service_mile"}
    assert disp.get(f"/jobs/{job}/pricing").status_code in (200, 403)
    fuel = jid(
        disp.post(
            "/jobs",
            {"source": "phone", "service_type": "fuel_delivery", "pickup_address": "1 Main"},
        )
    )
    response = disp.post(
        f"/jobs/{fuel}/price-preview",
        {"measurements": {"service_distance_miles": {"value": "3", "source": "routing_estimate"}}},
    )
    assert response.status_code == 422
    assert "No published rate schedule" in response.json()["detail"]


# ------------------------------------------------------------------ schedules and PINs


def test_schedules_and_pin_approval_over_http(http, db, shop) -> None:
    owner = sign_in(db, shop.owner)
    set_pin = owner.put("/me/approval-pin", {"pin": "482916", "current_password": PASSWORD})
    assert set_pin.status_code == 204
    assert (
        owner.put("/me/approval-pin", {"pin": "482916", "current_password": "wrong"}).status_code
        == 403
    )
    from app.rate_sheets import load_rate_sheet

    sheet = load_rate_sheet("big_jays")
    draft = owner.post(
        "/rate-schedules",
        {
            "schedule_key": sheet["schedule_key"],
            "service_types": sheet["service_types"],
            "effective_from": EPOCH.isoformat(),
            "rules": sheet["rules"],
        },
    )
    assert draft.status_code == 201
    no_pin = owner.post(
        f"/rate-schedules/{jid(draft)}/publish",
        {"approval": {"approver_user_id": str(shop.owner.user_id), "pin": "000000"}},
    )
    assert no_pin.status_code == 403
    assert no_pin.json()["detail"].startswith("Price approval failed")
    published = owner.post(
        f"/rate-schedules/{jid(draft)}/publish",
        {"approval": {"approver_user_id": str(shop.owner.user_id), "pin": "482916"}},
    )
    assert published.status_code == 200 and published.json()["status"] == "published"
    revision = owner.post(
        "/rate-schedules/revisions",
        {
            "schedule_key": sheet["schedule_key"],
            "rule_id": "tow_loaded_miles",
            "rate": "6.00",
            "effective_from": EPOCH.isoformat(),
            "reason": "fuel",
        },
    )
    assert revision.status_code == 201 and revision.json()["version"] == 2
    listed = owner.get("/rate-schedules").json()
    assert [(s["version"], s["status"]) for s in listed] == [(2, "draft"), (1, "published")]
    # A dispatcher can't publish, and can't revoke PINs.
    disp = sign_in(db, shop.disp)
    assert (
        disp.post(
            f"/rate-schedules/{revision.json()['id']}/publish",
            {"approval": {"approver_user_id": str(shop.owner.user_id), "pin": "482916"}},
        ).status_code
        == 403
    )
    from app.models import CompanyMembership

    owner_membership = db.scalar(
        select(CompanyMembership.id).where(CompanyMembership.user_id == shop.owner.user_id)
    )
    revoke_path = f"/members/{owner_membership}/approval-pin/revoke"
    assert disp.post(revoke_path, {"reason": "x"}).status_code == 403
    assert owner.post(revoke_path, {"reason": "rotating"}).status_code == 204


def test_pin_is_not_echoed_back(http, db, shop) -> None:
    owner = sign_in(db, shop.owner)
    response = owner.put("/me/approval-pin", {"pin": "123456", "current_password": PASSWORD})
    assert response.status_code == 422  # trivial PIN refused
    assert "123456" not in response.text


# ------------------------------------------------------------------ fleet


def test_fleet_routes(http, db, shop) -> None:
    owner = sign_in(db, shop.owner)
    truck = owner.post(
        "/trucks",
        {
            "unit_number": "T9",
            "truck_class": "medium",
            "body_type": "wheel_lift",
            "max_tow_weight_lbs": 16000,
        },
    )
    assert truck.status_code == 201
    assert owner.post(
        f"/trucks/{jid(truck)}/status", {"status": "out_of_service", "reason": "brakes"}
    ).json()["status"] == ("out_of_service")
    units = {t["unit_number"] for t in owner.get("/trucks?in_service_only=true").json()}
    assert "T9" not in units and "T1" in units
    duplicate = owner.post(
        "/trucks", {"unit_number": "T9", "truck_class": "medium", "body_type": "wheel_lift"}
    )
    assert duplicate.status_code == 422
    drivers = owner.get("/drivers?on_duty_only=true").json()
    assert {d["id"] for d in drivers} == {str(d.id) for d in shop.drivers}
    queue = owner.get(f"/drivers/{shop.drivers[0].id}/queue")
    assert queue.status_code == 200 and queue.json() == []
    disp = sign_in(db, shop.disp)
    assert (
        disp.post(
            "/trucks", {"unit_number": "T10", "truck_class": "light", "body_type": "rollback"}
        ).status_code
        == 403
    )
