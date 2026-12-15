# ruff: noqa: F811 - pytest fixtures are imported from other test modules
"""Route choices and routed loaded miles (owner request, 2026-12-14). No network: a fake
provider stands in for openrouteservice / Google."""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select, text

from app import job_routes, routing
from app.authz import PermissionDenied
from app.job_routes import choose_route, route_options, route_status
from app.jobs import JobConflict, JobError, JobNotFound
from app.pricing_models import JobMeasurement
from app.routing import RouteOption, RoutingUnavailable, configured_provider
from tests.test_api import http, sign_in  # noqa: F401 - fixtures
from tests.test_assignments import Shop, catalog, move  # noqa: F401
from tests.test_job_invoicing import drive_to, quoted_tow, shop, tow_schedule  # noqa: F401


class FakeRoutes:
    name = "fake"
    label = "Test routes"

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def routes(self, origin, destination):
        self.calls.append((origin, destination))
        return [
            RouteOption(Decimal("7.3"), 14, "Fastest route"),
            RouteOption(Decimal("9.6"), 18, "Alternative 1"),
        ]


@pytest.fixture
def fake(monkeypatch) -> FakeRoutes:
    provider = FakeRoutes()
    monkeypatch.setattr(job_routes, "configured_provider", lambda: provider)
    return provider


def with_destination(db, job, address="Yard, 9 Depot Rd, Ocala, FL"):
    db.execute(text("UPDATE jobs SET destination_address = :a WHERE id = :j"),
               {"a": address, "j": job.id})
    db.expire_all()
    return job


def routed(db, job):
    return db.scalars(select(JobMeasurement).where(
        JobMeasurement.job_id == job.id, JobMeasurement.kind == "routing_estimate")).all()


def test_dispatch_picks_a_route_and_a_difference_is_flagged(db, shop, tow_schedule, fake) -> None:
    job, _ = quoted_tow(db, shop)  # quoted at 7.30 loaded miles
    with_destination(db, job)
    options = route_options(db, shop.disp, job_id=job.id)
    assert fake.calls == [("1 Main St", "Yard, 9 Depot Rd, Ocala, FL")]
    assert options["quoted_miles"] == Decimal("7.30")
    assert [(o["miles"], o["differs_from_quote"]) for o in options["options"]] == [
        (Decimal("7.3"), False), (Decimal("9.6"), True)]
    status = choose_route(db, shop.disp, job_id=job.id, token=options["options"][1]["token"])
    assert status["routed_miles"] == Decimal("9.6") and status["needs_approval"] is True
    assert status["routed_by"] == "Test routes: Alternative 1"
    [row] = routed(db, job)
    assert row.value == Decimal("9.6") and row.recorded_by_user_id == shop.disp.user_id
    # Recorded once, never overwritten.
    with pytest.raises(JobConflict):
        choose_route(db, shop.disp, job_id=job.id, token=options["options"][0]["token"])


def test_a_matching_route_is_not_flagged(db, shop, tow_schedule, fake) -> None:
    job, _ = quoted_tow(db, shop)
    with_destination(db, job)
    token = route_options(db, shop.disp, job_id=job.id)["options"][0]["token"]
    assert choose_route(db, shop.disp, job_id=job.id, token=token)["needs_approval"] is False


def test_the_active_driver_can_choose_once_accepted(db, shop, tow_schedule, fake) -> None:
    job, _ = quoted_tow(db, shop)
    with_destination(db, job)
    driver, other = shop.driver_ctx
    move(db, shop.disp, job, "dispatched")
    with pytest.raises(JobError, match="from accepted"):
        route_options(db, driver, job_id=job.id)
    move(db, driver, job, "accepted")
    with pytest.raises(PermissionDenied):
        route_options(db, other, job_id=job.id)
    token = route_options(db, driver, job_id=job.id)["options"][1]["token"]
    with pytest.raises(PermissionDenied):
        choose_route(db, other, job_id=job.id, token=token)
    assert choose_route(db, driver, job_id=job.id, token=token)["needs_approval"] is True
    assert routed(db, job)[0].recorded_by_user_id == driver.user_id


def test_tokens_cannot_be_forged_moved_or_reused_late(db, shop, tow_schedule, fake,
                                                      monkeypatch) -> None:
    job, _ = quoted_tow(db, shop)
    second, _ = quoted_tow(db, shop)
    with_destination(db, job)
    with_destination(db, second)
    token = route_options(db, shop.disp, job_id=job.id)["options"][0]["token"]
    body, mac = token.split(".")
    import base64
    import json
    claims = json.loads(base64.urlsafe_b64decode(body))
    claims["miles"] = "1.0"
    forged = base64.urlsafe_b64encode(json.dumps(claims, sort_keys=True).encode()).decode()
    with pytest.raises(JobError, match="isn't valid"):
        choose_route(db, shop.disp, job_id=job.id, token=f"{forged}.{mac}")
    with pytest.raises(JobError, match="different job"):
        choose_route(db, shop.disp, job_id=second.id, token=token)
    monkeypatch.setattr(job_routes.time, "time", lambda: 10**10)
    with pytest.raises(JobError, match="out of date"):
        choose_route(db, shop.disp, job_id=job.id, token=token)
    assert routed(db, job) == [] and routed(db, second) == []


def test_a_route_looked_up_before_an_address_change_is_refused(db, shop, tow_schedule,
                                                               fake) -> None:
    """ChatGPT review of #109: a route for A to B can't be saved on a call now going to C."""
    job, _ = quoted_tow(db, shop)
    with_destination(db, job)
    token = route_options(db, shop.disp, job_id=job.id)["options"][1]["token"]
    with_destination(db, job, "Body shop, 40 SW 10th St, Ocala, FL")
    with pytest.raises(JobError, match="changed since these routes"):
        choose_route(db, shop.disp, job_id=job.id, token=token)
    assert routed(db, job) == []
    # Only spacing or capital letters changed: still the same places.
    with_destination(db, job, "Yard, 9 Depot Rd, Ocala, FL")
    token = route_options(db, shop.disp, job_id=job.id)["options"][0]["token"]
    with_destination(db, job, "  yard,  9 DEPOT Rd, Ocala, FL ")
    assert choose_route(db, shop.disp, job_id=job.id, token=token)["routed_miles"] == Decimal("7.3")


def test_needs_a_tow_with_both_addresses(db, shop, fake) -> None:
    lockout = shop.job("lockout")
    with pytest.raises(JobError, match="towing"):
        route_options(db, shop.disp, job_id=lockout.id)
    tow = shop.tow()
    with pytest.raises(JobError, match="destination"):
        route_options(db, shop.disp, job_id=tow.id)
    assert fake.calls == []


def test_other_companies_and_routing_off(db, shop, catalog, monkeypatch) -> None:
    tow = with_destination(db, shop.tow())
    rival = Shop(db, slug="b-towing")
    monkeypatch.setattr(job_routes, "configured_provider", lambda: None)
    with pytest.raises(JobNotFound):
        route_options(db, rival.disp, job_id=tow.id)
    with pytest.raises(RoutingUnavailable, match="isn't set up"):
        route_options(db, shop.disp, job_id=tow.id)
    assert route_status(db, shop.disp, job_id=tow.id)["routing_available"] is False


def test_provider_configuration() -> None:
    assert configured_provider({"ROUTING_PROVIDER": "off"}) is None
    assert configured_provider({}) is None
    demo = configured_provider({"ROUTING_PROVIDER": "demo", "APP_ENV": "development"})
    assert demo.name == "demo"
    with pytest.raises(RoutingUnavailable, match="local development"):
        configured_provider({"ROUTING_PROVIDER": "demo", "APP_ENV": "production"})
    with pytest.raises(RoutingUnavailable, match="ROUTING_API_KEY"):
        configured_provider({"ROUTING_PROVIDER": "ors"})
    google = configured_provider({"ROUTING_PROVIDER": "google", "ROUTING_API_KEY": "k"})
    assert google.name == "google"
    with pytest.raises(RoutingUnavailable, match="must be"):
        configured_provider({"ROUTING_PROVIDER": "mapquest", "ROUTING_API_KEY": "k"})


def test_openrouteservice_answers_are_read_in_miles(monkeypatch) -> None:
    sent = []

    def fake_get(url, headers):
        sent.append(("GET", url, headers))
        return {"features": [{"geometry": {"coordinates": [-82.1, 29.2]}}]}

    def fake_post(url, body, headers):
        sent.append(("POST", url, headers))
        return {"routes": [{"summary": {"distance": 12.345, "duration": 1500}},
                           {"summary": {"distance": 14.06, "duration": 1680}}]}

    monkeypatch.setattr(routing, "_get_json", fake_get)
    monkeypatch.setattr(routing, "_post_json", fake_post)
    options = routing.OpenRouteService("secret-key").routes("1 Main St", "9 Depot Rd")
    assert [(o.miles, o.minutes, o.summary) for o in options] == [
        (Decimal("12.3"), 25, "Fastest route"), (Decimal("14.1"), 28, "Alternative 1")]
    assert all("secret-key" not in url for _, url, _ in sent)
    assert all(headers["Authorization"] == "secret-key" for _, _, headers in sent)


def test_google_answers_are_read_in_miles(monkeypatch) -> None:
    monkeypatch.setattr(routing, "_post_json", lambda url, body, headers: {"routes": [
        {"distanceMeters": 16093, "duration": "1200s", "description": "I-75 N"}]})
    [option] = routing.GoogleRoutes("k").routes("a", "b")
    assert (option.miles, option.minutes, option.summary) == (Decimal("10.0"), 20, "I-75 N")


def test_http_lookup_and_choose(http, db, shop, tow_schedule, fake) -> None:
    job, _ = quoted_tow(db, shop)
    with_destination(db, job)
    disp = sign_in(db, shop.disp)
    assert disp.get(f"/jobs/{job.id}/routes").json()["routed_miles"] is None
    looked = disp.post(f"/jobs/{job.id}/routes/lookup", {})
    assert looked.status_code == 200, looked.text
    token = looked.json()["options"][1]["token"]
    chosen = disp.post(f"/jobs/{job.id}/routes/choose", {"token": token})
    assert chosen.status_code == 200, chosen.text
    assert chosen.json()["needs_approval"] is True
    assert disp.post(f"/jobs/{job.id}/routes/choose", {"token": "x.y"}).status_code == 422
