# ruff: noqa: F811 - pytest fixtures are imported from other test modules
"""Map points for a job's addresses (owner request, 2026-12-14). No network: a fake
geocoder stands in for the Census and Nominatim services."""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select, text

from app import geocoding, job_locate
from app.authz import PermissionDenied
from app.geocoding import GeocodingUnavailable, Point, configured_geocoder
from app.job_locate import locate_job
from app.job_models import JobEvent
from app.jobs import JobConflict, JobError, JobNotFound, update_job_details
from tests.test_api import http, sign_in  # noqa: F401 - fixtures
from tests.test_assignments import Shop, catalog, move  # noqa: F401
from tests.test_job_invoicing import quoted_tow, shop, tow_schedule  # noqa: F401


class FakeGeocoder:
    name = "fake"
    label = "Test geocoder"

    def __init__(self, unknown: tuple[str, ...] = ()) -> None:
        self.calls: list[str] = []
        self.unknown = unknown

    def locate(self, address):
        self.calls.append(address)
        if address in self.unknown:
            return None
        return Point(Decimal("29.187200"), Decimal("-82.140100"), address.upper())


@pytest.fixture
def fake(monkeypatch) -> FakeGeocoder:
    geocoder = FakeGeocoder()
    monkeypatch.setattr(job_locate, "configured_geocoder", lambda: geocoder)
    return geocoder


def with_destination(db, job, address="9 Depot Rd, Ocala, FL"):
    db.execute(text("UPDATE jobs SET destination_address = :a WHERE id = :j"),
               {"a": address, "j": job.id})
    db.expire_all()
    return job


def test_both_addresses_are_placed_and_the_change_is_in_history(db, shop, catalog, fake) -> None:
    job = with_destination(db, shop.tow())
    before = job.version
    result = locate_job(db, shop.disp, job_id=job.id, expected_version=before)
    assert result["located"] == ["pickup", "destination"] and result["not_found"] == []
    placed = result["job"]
    assert (placed.pickup_lat, placed.pickup_lng) == (Decimal("29.187200"), Decimal("-82.140100"))
    assert placed.destination_lat == Decimal("29.187200")
    assert placed.version == before + 1
    event = db.scalars(select(JobEvent).where(JobEvent.job_id == job.id)
                       .order_by(JobEvent.seq.desc())).first()
    assert set(event.payload["changes"]) == {"pickup_lat", "pickup_lng", "destination_lat",
                                             "destination_lng"}
    # Already placed: no lookup, no write.
    fake.calls.clear()
    again = locate_job(db, shop.disp, job_id=job.id, expected_version=placed.version)
    assert again["located"] == [] and fake.calls == [] and again["job"].version == placed.version


def test_a_changed_address_is_looked_up_again(db, shop, catalog, fake) -> None:
    job = shop.tow()
    placed = locate_job(db, shop.disp, job_id=job.id, expected_version=job.version)["job"]
    moved = update_job_details(db, shop.disp, job_id=job.id, expected_version=placed.version,
                               changes={"pickup_address": "2 Oak Ave", "pickup_lat": None,
                                        "pickup_lng": None})
    fake.calls.clear()
    result = locate_job(db, shop.disp, job_id=job.id, expected_version=moved.version)
    assert fake.calls == ["2 Oak Ave"] and result["located"] == ["pickup"]


def test_an_unknown_address_is_reported_and_nothing_is_saved(db, shop, catalog,
                                                             monkeypatch) -> None:
    geocoder = FakeGeocoder(unknown=("Yard",))
    monkeypatch.setattr(job_locate, "configured_geocoder", lambda: geocoder)
    job = with_destination(db, shop.tow(), "Yard")
    result = locate_job(db, shop.disp, job_id=job.id, expected_version=job.version)
    assert result["located"] == ["pickup"] and result["not_found"] == ["destination"]
    assert result["job"].destination_lat is None


def test_after_dispatch_a_reason_is_recorded(db, shop, tow_schedule, fake) -> None:
    job, _ = quoted_tow(db, shop)
    move(db, shop.disp, job, "dispatched")
    db.refresh(job)
    result = locate_job(db, shop.disp, job_id=job.id, expected_version=job.version)
    assert result["located"] == ["pickup"]
    event = db.scalars(select(JobEvent).where(JobEvent.job_id == job.id)
                       .order_by(JobEvent.seq.desc())).first()
    assert event.payload["reason"] == job_locate.REASON


def test_who_and_when(db, shop, catalog, fake) -> None:
    job = shop.tow()
    with pytest.raises(PermissionDenied):
        locate_job(db, shop.driver_ctx[0], job_id=job.id, expected_version=job.version)
    with pytest.raises(JobConflict):
        locate_job(db, shop.disp, job_id=job.id, expected_version=job.version + 5)
    assert fake.calls == []
    rival = Shop(db, slug="b-towing")
    with pytest.raises(JobNotFound):
        locate_job(db, rival.disp, job_id=job.id, expected_version=job.version)
    move(db, shop.disp, job, "cancelled", reason="Customer called back")
    db.refresh(job)
    with pytest.raises(JobError, match="closed"):
        locate_job(db, shop.disp, job_id=job.id, expected_version=job.version)


def test_lookup_off(db, shop, catalog, monkeypatch) -> None:
    monkeypatch.setattr(job_locate, "configured_geocoder", lambda: None)
    job = shop.tow()
    with pytest.raises(GeocodingUnavailable, match="isn't set up"):
        locate_job(db, shop.disp, job_id=job.id, expected_version=job.version)


def test_geocoder_configuration() -> None:
    assert configured_geocoder({}) is None
    assert configured_geocoder({"GEOCODER": "off"}) is None
    assert configured_geocoder({"GEOCODER": "census"}).name == "census"
    assert configured_geocoder({"GEOCODER": "nominatim"}).name == "nominatim"
    with pytest.raises(GeocodingUnavailable, match="https"):
        configured_geocoder({"GEOCODER": "nominatim", "GEOCODER_URL": "http://x"})
    assert configured_geocoder({"GEOCODER": "demo", "APP_ENV": "development"}).name == "demo"
    with pytest.raises(GeocodingUnavailable, match="local development"):
        configured_geocoder({"GEOCODER": "demo", "APP_ENV": "production"})
    with pytest.raises(GeocodingUnavailable, match="must be"):
        configured_geocoder({"GEOCODER": "bing"})


def test_census_and_nominatim_answers_are_read(monkeypatch) -> None:
    sent = []

    def census(url, headers):
        sent.append(url)
        return {"result": {"addressMatches": [{"matchedAddress": "110 SE WATULA AVE, OCALA, FL",
                                               "coordinates": {"x": -82.1301234, "y": 29.1871}}]}}

    monkeypatch.setattr(geocoding, "_get_json", census)
    point = geocoding.CensusGeocoder().locate("110 SE Watula Ave, Ocala, FL")
    assert (point.lat, point.lng) == (Decimal("29.187100"), Decimal("-82.130123"))
    assert sent[0].startswith("https://geocoding.geo.census.gov/")
    monkeypatch.setattr(geocoding, "_get_json",
                        lambda url, headers: {"result": {"addressMatches": []}})
    assert geocoding.CensusGeocoder().locate("nowhere") is None
    monkeypatch.setattr(geocoding, "_get_json", lambda url, headers: [
        {"lat": "29.2", "lon": "-82.1", "display_name": "Ocala"}])
    point = geocoding.NominatimGeocoder("https://nominatim.example", "agent").locate("Ocala")
    assert (point.lat, point.lng) == (Decimal("29.200000"), Decimal("-82.100000"))
    monkeypatch.setattr(geocoding, "_get_json", lambda url, headers: [
        {"lat": "999", "lon": "-82.1"}])
    assert geocoding.NominatimGeocoder("https://n.example", "a").locate("x") is None


def test_http_locate(http, db, shop, catalog, fake) -> None:
    job = shop.tow()
    disp = sign_in(db, shop.disp)
    answer = disp.post(f"/jobs/{job.id}/locate", {"expected_version": job.version})
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["located"] == ["pickup"] and body["job"]["pickup_lat"] == "29.187200"
    listed = disp.get("/jobs").json()
    assert any(row["pickup_lng"] == "-82.140100" for row in listed)
