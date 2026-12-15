"""Driving routes between two addresses, from a configured provider (owner request, 2026-12-14).

Providers (``ROUTING_PROVIDER``):

- ``off`` (default): routing isn't set up; the app keeps typed miles only.
- ``ors``: openrouteservice.org (free key, ``ROUTING_API_KEY``). Geocodes both addresses,
  then asks for up to three alternative driving routes.
- ``google``: Google Routes API (``ROUTING_API_KEY``), alternatives included. Billed by
  Google past its free monthly allowance, so it's only used when the owner adds a key.
- ``demo``: made-up routes for local testing, refused outside development.

Nothing here stores anything. The key is sent only in request headers, never in a URL,
and is never logged or put in an error message.
"""

from __future__ import annotations

import hashlib
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Protocol

from app.config_check import app_env

TIMEOUT_SECONDS = 10
MAX_OPTIONS = 3
_METERS_PER_MILE = Decimal("1609.344")
_TENTH = Decimal("0.1")


class RoutingUnavailable(Exception):
    """Routing isn't set up, or the provider couldn't answer. Maps to HTTP 503/422."""


@dataclass(frozen=True)
class RouteOption:
    miles: Decimal  # one decimal place
    minutes: int
    summary: str


class RoutingProvider(Protocol):
    name: str
    label: str

    def routes(self, origin: str, destination: str) -> list[RouteOption]: ...


def _tenths(value: Decimal) -> Decimal:
    return value.quantize(_TENTH, rounding=ROUND_HALF_UP)


def _post_json(url: str, body: dict[str, Any], headers: dict[str, str]) -> Any:
    request = urllib.request.Request(  # noqa: S310 - fixed https URLs only
        url,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Accept": "application/json", **headers},
        method="POST",
    )
    return _send(request)


def _get_json(url: str, headers: dict[str, str]) -> Any:
    request = urllib.request.Request(  # noqa: S310 - fixed https URLs only
        url, headers={"Accept": "application/json", **headers}, method="GET"
    )
    return _send(request)


def _send(request: urllib.request.Request) -> Any:
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
            return json.loads(response.read(2_000_000))
    except urllib.error.HTTPError as exc:
        raise RoutingUnavailable(f"The routing service answered {exc.code}.") from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        raise RoutingUnavailable("The routing service couldn't be reached.") from None


class OpenRouteService:
    name = "openrouteservice"
    label = "openrouteservice.org"
    _BASE = "https://api.openrouteservice.org"

    def __init__(self, api_key: str) -> None:
        self._headers = {"Authorization": api_key}

    def _locate(self, address: str) -> list[float]:
        query = urllib.parse.urlencode({"text": address, "size": 1, "boundary.country": "US"})
        found = _get_json(f"{self._BASE}/geocode/search?{query}", self._headers)
        features = found.get("features") or [] if isinstance(found, dict) else []
        if not features:
            raise RoutingUnavailable(f"Couldn't find the address {address!r} on the map.")
        return list(features[0]["geometry"]["coordinates"][:2])  # [lon, lat]

    def routes(self, origin: str, destination: str) -> list[RouteOption]:
        start, end = self._locate(origin), self._locate(destination)
        body = {
            "coordinates": [start, end],
            "units": "mi",
            "instructions": False,
            "alternative_routes": {"target_count": MAX_OPTIONS, "share_factor": 0.6,
                                   "weight_factor": 1.6},
        }
        try:
            answer = _post_json(f"{self._BASE}/v2/directions/driving-car", body, self._headers)
        except RoutingUnavailable:
            # Alternatives are limited to shorter trips; ask once more for the main route.
            body.pop("alternative_routes")
            answer = _post_json(f"{self._BASE}/v2/directions/driving-car", body, self._headers)
        options = []
        for index, route in enumerate((answer or {}).get("routes", [])[:MAX_OPTIONS]):
            summary = route.get("summary", {})
            options.append(RouteOption(
                miles=_tenths(Decimal(str(summary.get("distance", 0)))),
                minutes=round(float(summary.get("duration", 0)) / 60),
                summary="Fastest route" if index == 0 else f"Alternative {index}",
            ))
        return options


class GoogleRoutes:
    name = "google"
    label = "Google Maps"
    _URL = "https://routes.googleapis.com/directions/v2:computeRoutes"

    def __init__(self, api_key: str) -> None:
        self._headers = {
            "X-Goog-Api-Key": api_key,
            "X-Goog-FieldMask": "routes.distanceMeters,routes.duration,routes.description",
        }

    def routes(self, origin: str, destination: str) -> list[RouteOption]:
        answer = _post_json(self._URL, {
            "origin": {"address": origin},
            "destination": {"address": destination},
            "travelMode": "DRIVE",
            "computeAlternativeRoutes": True,
            "units": "IMPERIAL",
        }, self._headers)
        options = []
        for index, route in enumerate((answer or {}).get("routes", [])[:MAX_OPTIONS]):
            meters = Decimal(str(route.get("distanceMeters", 0)))
            seconds = str(route.get("duration", "0s")).rstrip("s") or "0"
            options.append(RouteOption(
                miles=_tenths(meters / _METERS_PER_MILE),
                minutes=round(float(seconds) / 60),
                summary=(route.get("description") or ("Fastest route" if index == 0
                                                     else f"Alternative {index}"))[:80],
            ))
        return options


class DemoRoutes:
    """Made-up but repeatable routes, so the screens can be tried without a key."""

    name = "demo"
    label = "Demo routes (made-up distances)"

    def routes(self, origin: str, destination: str) -> list[RouteOption]:
        seed = int(hashlib.sha256(f"{origin}|{destination}".encode()).hexdigest()[:6], 16)
        base = Decimal(3 + seed % 40) + Decimal(seed % 10) / 10
        return [
            RouteOption(_tenths(base), int(base * 2) + 4, "Demo: fastest route"),
            RouteOption(
                _tenths(base * Decimal("1.12")), int(base * 2) + 9, "Demo: avoids highways"
            ),
            RouteOption(_tenths(base * Decimal("0.94")), int(base * 2) + 14, "Demo: shortest"),
        ]


def configured_provider(env: dict[str, str] | None = None) -> RoutingProvider | None:
    """The provider the environment names, or ``None`` when routing is off."""
    source = os.environ if env is None else env
    kind = source.get("ROUTING_PROVIDER", "off").strip().lower()
    key = source.get("ROUTING_API_KEY", "").strip()
    if kind in ("", "off"):
        return None
    if kind == "demo":
        if app_env(source) != "development":
            raise RoutingUnavailable("Demo routes are only for local development.")
        return DemoRoutes()
    if kind not in ("ors", "google"):
        raise RoutingUnavailable("ROUTING_PROVIDER must be off, ors, google or demo.")
    if not key:
        raise RoutingUnavailable("Routing needs ROUTING_API_KEY for the chosen provider.")
    return OpenRouteService(key) if kind == "ors" else GoogleRoutes(key)
