"""Website tow requests: the public form endpoint, the review queue and the owner's key."""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app import mail, web_requests
from app.authz import PermissionDenied
from app.main import app
from app.models import AuditEvent, AuthRateLimit
from app.rate_limits import limit_key
from app.web_request_models import WebIntake, WebRequest
from tests.test_api import ORIGIN, http, sign_in  # noqa: F401 - fixture
from tests.test_assignments import Shop, catalog  # noqa: F401 - fixture

PATH = "/api/v1/public/web-requests"
SITE = "https://big-jays-rescue.base44.app"

FORM = {
    "name": "  Pat   Rivera ",
    "phone": "(352) 555-0142",
    "email": "Pat@Example.com",
    "vehicle": "2014 Mazda 6",
    "pickup_address": "I-75 NB near exit 350, Ocala FL",
    "pickup_lat": "29.187233",
    "pickup_lng": -82.140091,
    "dropoff_address": "9 Depot Rd, Ocala FL",
    "service": "Towing",
    "when_needed": "Right now",
    "problem": "Won't start after a stall.\nHazards on.",
    "website": "",
}


def _clear_client_limit(db: Session) -> None:
    with db.get_bind().engine.begin() as conn:
        conn.execute(
            delete(AuthRateLimit).where(
                AuthRateLimit.key_hash == limit_key("web-intake-client", "testclient")
            )
        )


@pytest.fixture
def shop(db: Session, catalog) -> Shop:  # noqa: F811
    return Shop(db)


@pytest.fixture
def site(db: Session, http, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:  # noqa: F811
    monkeypatch.setenv("WEB_INTAKE_ALLOWED_ORIGINS", f"{SITE}, https://bad origin, http://x.test")
    mailer = mail.MemoryMailer()
    mail.set_mailer(mailer)
    _clear_client_limit(db)
    client = TestClient(app, base_url=ORIGIN)
    client.outbox = mailer.outbox  # type: ignore[attr-defined]
    yield client
    _clear_client_limit(db)
    mail.set_mailer(None)


def _key(db: Session, shop: Shop) -> str:
    key, _ = web_requests.create_intake_key(db, shop.owner)
    # Inside the test's outer transaction this only releases the savepoint, so a refused
    # request (which rolls its session back, as a real request would) keeps the setup.
    db.commit()
    return key


def _post(client: TestClient, key: str | None, body=None, origin: str | None = None):
    headers = {"X-Intake-Key": key} if key else {}
    if origin:
        headers["Origin"] = origin
    return client.post(PATH, json=FORM if body is None else body, headers=headers)


def _queued(db: Session, shop: Shop) -> list[WebRequest]:
    return list(db.scalars(select(WebRequest).where(WebRequest.company_id == shop.company.id)))


# ------------------------------------------------------------------ owner key


def test_owner_makes_a_key_shown_once_and_stored_as_a_hash(db: Session, shop) -> None:
    key, settings = web_requests.create_intake_key(db, shop.owner)
    assert key.startswith("stmwi_") and len(key) > 40
    assert settings["enabled"] is True and settings["key_hint"] == key[:10]
    row = db.get(WebIntake, shop.company.id)
    assert row.key_hash != key and key not in str(row.key_hash)
    audit = db.scalars(select(AuditEvent).where(AuditEvent.action == "web_intake.key_created"))
    (event,) = list(audit)
    assert key not in str(event.details)


def test_only_the_owner_manages_the_key(db: Session, shop) -> None:
    for actor in (shop.disp, shop.billing, shop.driver_ctx[0]):
        with pytest.raises(PermissionDenied):
            web_requests.create_intake_key(db, actor)
        with pytest.raises(PermissionDenied):
            web_requests.set_alert_email(db, actor, email="x@example.com")


def test_replacing_or_turning_off_the_key_stops_the_old_one(db: Session, shop, site) -> None:
    old = _key(db, shop)
    new = _key(db, shop)
    assert _post(site, old).status_code == 401
    assert _post(site, new).status_code == 201
    web_requests.turn_off_intake(db, shop.owner)
    db.commit()
    assert _post(site, new, {**FORM, "phone": "352-555-0199"}).status_code == 401
    assert len(_queued(db, shop)) == 1


def test_key_routes_over_http(db: Session, shop, http) -> None:  # noqa: F811
    owner = sign_in(db, shop.owner)
    made = owner.post("/web-intake/key")
    assert made.status_code == 201, made.text
    assert made.json()["key"].startswith("stmwi_")
    shown = owner.get("/web-intake").json()
    assert "key" not in shown and shown["enabled"] is True
    assert owner.put("/web-intake/alert-email", {"email": " Dispatch@BigJays.example "}).json()[
        "alert_email"
    ] == "dispatch@bigjays.example"
    assert owner.put("/web-intake/alert-email", {"email": "nope"}).status_code == 422
    assert owner.post("/web-intake/key/remove").json()["enabled"] is False
    dispatcher = sign_in(db, shop.disp)
    assert dispatcher.post("/web-intake/key").status_code == 403


# ------------------------------------------------------------------ the public form


def test_form_lands_in_the_right_companys_queue(db: Session, shop, site) -> None:
    other = Shop(db, "b-towing")
    key = _key(db, shop)
    _key(db, other)
    response = _post(site, key, {**FORM, "company_id": str(other.company.id)})
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["received"] is True and len(body["reference"]) == 8
    (row,) = _queued(db, shop)
    assert _queued(db, other) == []
    assert row.status == "new" and row.customer_name == "Pat Rivera"
    assert row.phone == "+13525550142" and row.email == "pat@example.com"
    assert row.service == "tow" and row.service_label == "Towing" and row.lead == "service"
    assert row.vehicle == "2014 Mazda 6" and row.when_needed == "Right now"
    assert row.pickup_lat == Decimal("29.187233") and row.pickup_lng == Decimal("-82.140091")
    assert row.problem == "Won't start after a stall.\nHazards on."
    assert row.reviewed_at is None and row.job_id is None
    assert body["reference"] == row.id.hex[:8].upper()


def test_nothing_is_dispatched_or_made_a_job(db: Session, shop, site) -> None:
    from app.job_models import Job

    before = db.scalar(select(func.count()).select_from(Job))
    assert _post(site, _key(db, shop)).status_code == 201
    assert db.scalar(select(func.count()).select_from(Job)) == before


@pytest.mark.parametrize(
    ("service", "when", "service_type", "lead"),
    [
        ("Auto repair", "This week", None, "shop"),
        ("Towing", "Just pricing it", "tow", "quote"),
        ("Winching", "Today", "winch_out", "service"),
        ("Jump start", "Right now", "jump_start", "service"),
        ("Motorcycle towing", "Tomorrow", None, "service"),
        (None, None, None, "service"),
    ],
)
def test_service_and_when_set_the_lead(db, shop, site, service, when, service_type, lead) -> None:
    body = {**FORM, "service": service, "when_needed": when}
    assert _post(site, _key(db, shop), body).status_code == 201
    (row,) = _queued(db, shop)
    assert (row.service, row.lead) == (service_type, lead)
    assert row.service_label == service


def test_quotes_and_shop_work_stay_out_of_the_dispatch_queue(db, shop, clear_service_ip) -> None:
    tow = _submit(db, shop)
    shop_work = _submit(db, shop, phone="352-555-0101", service="Auto repair")
    pricing = _submit(db, shop, phone="352-555-0102", when_needed="Just pricing it")
    dispatch = web_requests.list_requests(db, shop.disp, queue="dispatch")
    quotes = web_requests.list_requests(db, shop.disp, queue="quote")
    assert [r.id for r in dispatch] == [tow.id]
    assert {r.id for r in quotes} == {shop_work.id, pricing.id}
    assert web_requests.count_new(db, shop.disp) == {"dispatch": 1, "quote": 2}
    assert len(web_requests.list_requests(db, shop.disp)) == 3
    with pytest.raises(web_requests.WebRequestError):
        web_requests.list_requests(db, shop.disp, queue="everything")


def test_split_vehicle_fields_and_half_a_location(db: Session, shop, site) -> None:
    body = {k: v for k, v in FORM.items() if k not in ("vehicle", "pickup_lng")}
    body.update(vehicle_year="2014", vehicle_make="Mazda", vehicle_model="6", vehicle_color="red")
    assert _post(site, _key(db, shop), body).status_code == 201
    (row,) = _queued(db, shop)
    assert row.vehicle == "2014 red Mazda 6"
    assert row.pickup_lat is None and row.pickup_lng is None


@pytest.mark.parametrize(
    "change",
    [
        {"name": ""},
        {"name": None},
        {"phone": ""},
        {"phone": "call me maybe"},
        {"pickup_address": "   "},
        {"problem": "cheap pills at https://spam.example"},
        {"name": "Visit www.spam.example"},
        {"problem": "x" * 1001},
        {"email": "not-an-email"},
        {"pickup_lat": "north"},
        {"pickup_lat": "95", "pickup_lng": "0"},
        {"name": "Bad\x07name"},
        {"service": 7},
    ],
)
def test_bad_fields_are_refused(db: Session, shop, site, change) -> None:
    response = _post(site, _key(db, shop), {**FORM, **change})
    assert response.status_code == 422, response.text
    assert isinstance(response.json()["detail"], str)
    assert _queued(db, shop) == []


def test_missing_or_unknown_key_is_one_answer(db: Session, shop, site) -> None:
    _key(db, shop)
    for key in (None, "", "stmwi_wrong", "something-else", "stmwi_" + "a" * 200):
        response = _post(site, key)
        assert response.status_code == 401
        assert response.json() == {"detail": web_requests_call_us(), "code": "intake_key"}
    assert _queued(db, shop) == []


def web_requests_call_us() -> str:
    from app.api.routes_web_requests import CALL_US

    return CALL_US


def test_honeypot_looks_like_success_but_stores_nothing(db: Session, shop, site) -> None:
    response = _post(site, _key(db, shop), {**FORM, "website": "http://bot.example"})
    assert response.status_code == 201 and len(response.json()["reference"]) == 8
    assert _queued(db, shop) == []
    assert site.outbox == []


def test_double_submit_is_one_request(db: Session, shop, site) -> None:
    key = _key(db, shop)
    first = _post(site, key).json()["reference"]
    again = _post(site, key, {**FORM, "pickup_address": "i-75 nb  near exit 350, ocala fl"})
    assert again.json()["reference"] == first
    assert len(_queued(db, shop)) == 1
    assert _post(site, key, {**FORM, "phone": "352-555-0177"}).status_code == 201
    assert len(_queued(db, shop)) == 2


def test_per_company_budget(db: Session, shop, site, monkeypatch) -> None:
    monkeypatch.setattr(web_requests, "PER_COMPANY_PER_10_MIN", 2)
    key = _key(db, shop)
    for n in range(2):
        assert _post(site, key, {**FORM, "phone": f"352-555-01{n:02d}"}).status_code == 201
    over = _post(site, key, {**FORM, "phone": "352-555-0188"})
    assert over.status_code == 429 and "Retry-After" in over.headers
    assert len(_queued(db, shop)) == 2


def test_per_company_budget_counts_refused_and_honeypot_attempts(
    db, shop, site, monkeypatch
) -> None:
    monkeypatch.setattr(web_requests, "PER_COMPANY_PER_10_MIN", 2)
    key = _key(db, shop)
    assert _post(site, key, {**FORM, "phone": "not a phone"}).status_code == 422
    assert _post(site, key, {**FORM, "website": "bot"}).status_code == 201
    over = _post(site, key, {**FORM, "phone": "352-555-0166"})
    assert over.status_code == 429
    assert _queued(db, shop) == []


def test_per_client_budget_counts_bad_keys(db: Session, shop, site, monkeypatch) -> None:
    monkeypatch.setattr(web_requests, "PER_CLIENT_PER_10_MIN", 3)
    key = _key(db, shop)
    for _ in range(3):
        assert _post(site, "stmwi_guess").status_code == 401
    assert _post(site, key).status_code == 429


def test_oversized_body_is_refused(db: Session, shop, site) -> None:
    response = _post(site, _key(db, shop), {**FORM, "problem": "x" * 20_000})
    assert response.status_code == 413


# ------------------------------------------------------------------ browser origins (CORS)


def test_listed_origin_gets_cors_headers(db: Session, shop, site) -> None:
    response = _post(site, _key(db, shop), origin=SITE)
    assert response.status_code == 201
    assert response.headers["Access-Control-Allow-Origin"] == SITE
    assert response.headers["Vary"] == "Origin"
    preflight = site.options(
        PATH,
        headers={
            "Origin": SITE,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type, x-intake-key",
        },
    )
    assert preflight.status_code == 204
    assert "X-Intake-Key" in preflight.headers["Access-Control-Allow-Headers"]


def test_unlisted_origin_is_refused(db: Session, shop, site) -> None:
    key = _key(db, shop)
    for origin in ("https://evil.example", "http://x.test", "null"):
        response = _post(site, key, origin=origin)
        assert response.status_code == 403
        assert "Access-Control-Allow-Origin" not in response.headers
        assert site.options(PATH, headers={"Origin": origin}).status_code == 403
    assert _queued(db, shop) == []


def test_other_routes_get_no_cors(db: Session, shop, site) -> None:
    response = site.get("/api/v1/health", headers={"Origin": SITE})
    assert "Access-Control-Allow-Origin" not in response.headers


def test_allowed_origins_parsing() -> None:
    env = {"WEB_INTAKE_ALLOWED_ORIGINS": " https://A.example/ ,https://b.example:8443, "
           "http://c.example, https://d.example/path, ,"}
    assert web_requests.allowed_origins(env) == {"https://a.example", "https://b.example:8443"}
    assert web_requests.allowed_origins({}) == frozenset()


# ------------------------------------------------------------------ alert email


def test_alert_email_goes_to_the_company_address(db: Session, shop, site) -> None:
    key = _key(db, shop)
    web_requests.set_alert_email(db, shop.owner, email="dispatch@bigjays.example")
    db.commit()
    assert _post(site, key, {**FORM, "service": "Auto repair"}).status_code == 201
    (message,) = site.outbox
    assert message.to == "dispatch@bigjays.example"
    assert "Pat Rivera" in message.subject
    assert "+13525550142" in message.text and "I-75 NB near exit 350" in message.text
    assert "shop work" in message.text and "Nothing has been dispatched" in message.text
    assert message.subject.startswith("New website quote request")
    (row,) = _queued(db, shop)
    assert message.idempotency_key == f"web-request:{row.id}"


def test_no_alert_address_no_email_and_mail_failure_keeps_request(db, shop, site) -> None:
    key = _key(db, shop)
    assert _post(site, key).status_code == 201
    assert site.outbox == []
    web_requests.set_alert_email(db, shop.owner, email="dispatch@bigjays.example")
    db.commit()
    mail.set_mailer(mail.MemoryMailer(fail_with="provider_down"))
    assert _post(site, key, {**FORM, "phone": "352-555-0111"}).status_code == 201
    assert len(_queued(db, shop)) == 2


# ------------------------------------------------------------------ dispatch review


def _submit(db: Session, shop: Shop, **change) -> WebRequest:
    key = _key(db, shop)
    result = web_requests.submit(
        db, key=key, data={**FORM, **change}, origin=None, client_ip="10.0.0.9"
    )
    return db.get(WebRequest, result.request_id)


@pytest.fixture
def clear_service_ip(db: Session) -> Iterator[None]:
    def clear():
        with db.get_bind().engine.begin() as conn:
            conn.execute(
                delete(AuthRateLimit).where(
                    AuthRateLimit.key_hash == limit_key("web-intake-client", "10.0.0.9")
                )
            )

    clear()
    yield
    clear()


def test_dispatcher_takes_a_request_as_a_call(db, shop, http, clear_service_ip) -> None:  # noqa: F811
    request = _submit(db, shop)
    api = sign_in(db, shop.disp)
    listed = api.get("/web-requests")
    assert listed.status_code == 200
    assert [r["id"] for r in listed.json()] == [str(request.id)]
    assert api.get("/web-requests/count").json() == {"dispatch": 1, "quote": 0}
    job = api.post("/jobs", {
        "source": "web", "service_type": "tow", "tow_authority": "consent",
        "pickup_address": request.pickup_address,
    })
    assert job.status_code == 201, job.text
    accepted = api.post(f"/web-requests/{request.id}/accept", {"job_id": job.json()["id"]})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "accepted"
    assert accepted.json()["job_id"] == job.json()["id"]
    assert api.get("/web-requests").json() == []
    again = api.post(f"/web-requests/{request.id}/accept", {"job_id": job.json()["id"]})
    assert again.status_code == 409
    (event,) = db.scalars(select(AuditEvent).where(AuditEvent.action == "web_request.accepted"))
    assert event.actor_user_id == shop.disp.user_id


def test_only_web_jobs_link_and_one_job_per_request(db, shop, clear_service_ip) -> None:
    first = _submit(db, shop)
    second = _submit(db, shop, phone="352-555-0123")
    phone_job = shop.job("lockout")
    with pytest.raises(web_requests.WebRequestError):
        web_requests.accept(db, shop.disp, request_id=first.id, job_id=phone_job.id)
    from app.jobs import create_job

    web_job = create_job(
        db, shop.disp, source="web", service_type="lockout", pickup_address="1 Main St"
    )
    web_requests.accept(db, shop.disp, request_id=first.id, job_id=web_job.id)
    with pytest.raises(web_requests.WebRequestConflict):
        web_requests.accept(db, shop.disp, request_id=second.id, job_id=web_job.id)


def test_dismiss_needs_a_reason_and_closes_it(db, shop, clear_service_ip) -> None:
    request = _submit(db, shop)
    with pytest.raises(web_requests.WebRequestError):
        web_requests.dismiss(db, shop.disp, request_id=request.id, reason="  ")
    done = web_requests.dismiss(db, shop.disp, request_id=request.id, reason="Spam, fake number")
    assert done.status == "dismissed" and done.reviewed_at is not None
    assert web_requests.list_requests(db, shop.disp) == []
    assert [r.id for r in web_requests.list_requests(db, shop.disp, status="dismissed")] == [
        request.id
    ]
    with pytest.raises(web_requests.WebRequestConflict):
        web_requests.dismiss(db, shop.disp, request_id=request.id, reason="again")


def test_other_companies_and_drivers_cant_see_or_act(db, shop, http, clear_service_ip) -> None:  # noqa: F811
    other = Shop(db, "b-towing")
    request = _submit(db, shop)
    assert web_requests.list_requests(db, other.disp) == []
    with pytest.raises(Exception) as caught:
        web_requests.dismiss(db, other.disp, request_id=request.id, reason="not mine")
    assert "not found" in str(caught.value).lower()
    with pytest.raises(PermissionDenied):
        web_requests.list_requests(db, shop.driver_ctx[0])
    api = sign_in(db, other.disp)
    assert api.get("/web-requests").json() == []
    cross = api.post(f"/web-requests/{request.id}/dismiss", {"reason": "x"})
    assert cross.status_code == 404
    hijack = sign_in(db, other.disp).other_company(shop.company.id).get("/web-requests")
    assert hijack.status_code == 403
    db.refresh(request)
    assert request.status == "new"


def test_review_routes_need_csrf(db, shop, http, clear_service_ip) -> None:  # noqa: F811
    request = _submit(db, shop)
    api = sign_in(db, shop.disp)
    response = api.post(f"/web-requests/{request.id}/dismiss", {"reason": "spam"}, csrf=False)
    assert response.status_code == 403
