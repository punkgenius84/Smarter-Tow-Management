"""Turn an address into a map point, from a configured free geocoder (owner request, 2026-12-14).

Geocoders (``GEOCODER``):

- ``off`` (default): no lookups; the map shows only driver locations.
- ``census``: the U.S. Census Bureau geocoder. Free, no key, public domain data, U.S.
  street addresses only. The address is sent to geocoding.geo.census.gov.
- ``nominatim``: OpenStreetMap's Nominatim. Free, no key, but its public server allows
  about one request a second and needs an identifying ``GEOCODER_USER_AGENT``; a busy
  company should run its own server and set ``GEOCODER_URL``.
- ``demo``: made-up points near Ocala, FL, for local testing, refused outside development.

Nothing here stores anything or logs an address.
"""

from __future__ import annotations

import hashlib
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol

from app.config_check import app_env

TIMEOUT_SECONDS = 10
_SIX = Decimal("0.000001")
_DEFAULT_AGENT = "SmarterTowManagement/1.0"


class GeocodingUnavailable(Exception):
    """The geocoder isn't set up, or couldn't answer. Maps to HTTP 503."""


@dataclass(frozen=True)
class Point:
    lat: Decimal
    lng: Decimal
    matched: str


def _point(lat: Any, lng: Any, matched: Any) -> Point | None:
    try:
        lat_d = Decimal(str(lat)).quantize(_SIX)
        lng_d = Decimal(str(lng)).quantize(_SIX)
    except (ArithmeticError, ValueError):
        return None
    if not (-90 <= lat_d <= 90 and -180 <= lng_d <= 180):
        return None
    return Point(lat_d, lng_d, str(matched or "")[:200])


class Geocoder(Protocol):
    name: str
    label: str

    def locate(self, address: str) -> Point | None: ...


def _get_json(url: str, headers: dict[str, str]) -> Any:
    request = urllib.request.Request(  # noqa: S310 - fixed https URLs only
        url, headers={"Accept": "application/json", **headers}, method="GET"
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
            return json.loads(response.read(2_000_000))
    except urllib.error.HTTPError as exc:
        raise GeocodingUnavailable(f"The address lookup service answered {exc.code}.") from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        raise GeocodingUnavailable("The address lookup service couldn't be reached.") from None


class CensusGeocoder:
    name = "census"
    label = "U.S. Census geocoder"
    _URL = "https://geocoding.geo.census.gov/geocoder/locations/onelineaddress"

    def locate(self, address: str) -> Point | None:
        query = urllib.parse.urlencode(
            {"address": address, "benchmark": "Public_AR_Current", "format": "json"}
        )
        answer = _get_json(f"{self._URL}?{query}", {"User-Agent": _DEFAULT_AGENT})
        result = answer.get("result") if isinstance(answer, dict) else None
        matches = (result or {}).get("addressMatches") or []
        if not matches:
            return None
        best = matches[0]
        coords = best.get("coordinates") or {}
        return _point(coords.get("y"), coords.get("x"), best.get("matchedAddress"))


class NominatimGeocoder:
    name = "nominatim"
    label = "OpenStreetMap Nominatim"

    def __init__(self, base_url: str, user_agent: str) -> None:
        self._url = base_url.rstrip("/") + "/search"
        self._headers = {"User-Agent": user_agent}

    def locate(self, address: str) -> Point | None:
        query = urllib.parse.urlencode(
            {"q": address, "format": "jsonv2", "limit": 1, "countrycodes": "us"}
        )
        answer = _get_json(f"{self._url}?{query}", self._headers)
        if not isinstance(answer, list) or not answer:
            return None
        best = answer[0]
        return _point(best.get("lat"), best.get("lon"), best.get("display_name"))


class DemoGeocoder:
    """Deterministic made-up points within about 15 miles of Ocala, FL."""

    name = "demo"
    label = "Demo map points (made up)"

    def locate(self, address: str) -> Point | None:
        if not address.strip():
            return None
        digest = hashlib.sha256(address.strip().lower().encode()).digest()
        lat = Decimal("29.1872") + (Decimal(digest[0]) - 128) / Decimal(600)
        lng = Decimal("-82.1401") + (Decimal(digest[1]) - 128) / Decimal(600)
        return _point(lat, lng, f"{address.strip()} (demo point)")


def configured_geocoder(env: dict[str, str] | None = None) -> Geocoder | None:
    """The geocoder the environment names, or ``None`` when lookups are off."""
    source = os.environ if env is None else env
    kind = source.get("GEOCODER", "off").strip().lower()
    if kind in ("", "off"):
        return None
    if kind == "census":
        return CensusGeocoder()
    if kind == "nominatim":
        base = source.get("GEOCODER_URL", "").strip() or "https://nominatim.openstreetmap.org"
        if not base.startswith("https://"):
            raise GeocodingUnavailable("GEOCODER_URL must start with https://.")
        agent = source.get("GEOCODER_USER_AGENT", "").strip() or _DEFAULT_AGENT
        return NominatimGeocoder(base, agent)
    if kind == "demo":
        if app_env(source) != "development":
            raise GeocodingUnavailable("Demo map points are only for local development.")
        return DemoGeocoder()
    raise GeocodingUnavailable("GEOCODER must be off, census, nominatim or demo.")
