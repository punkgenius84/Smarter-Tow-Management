"""Post-deploy smoke test for a running API instance (issue #57).

    python scripts/smoke_test.py https://api.example.com

Standard library only, so it runs from any machine or CI job. It makes read-only requests
that need no account and change nothing: probes, the request-ID contract and an
unauthenticated call. Exit code 0 means every check passed. It never prints response
bodies beyond the small status fields it checks.
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

PROBE_ID = "smoke-test-0001"


def _lower(headers) -> dict[str, str]:
    # HTTP header names are case-insensitive; uvicorn sends them lowercase.
    return {name.lower(): value for name, value in headers.items()}


def fetch(base: str, path: str, headers: dict[str, str] | None = None):
    request = urllib.request.Request(base.rstrip("/") + path, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310 - fixed scheme check below
            return response.status, _lower(response.headers), response.read()
    except urllib.error.HTTPError as error:
        return error.code, _lower(error.headers), error.read()


def run(base: str) -> list[str]:
    if not base.startswith(("http://", "https://")):
        return ["Base URL must start with http:// or https://."]
    failures: list[str] = []

    def check(condition: bool, message: str) -> None:
        print(("PASS " if condition else "FAIL ") + message)
        if not condition:
            failures.append(message)

    status, headers, body = fetch(base, "/api/v1/health")
    check(status == 200, "liveness /api/v1/health returns 200")
    check(json.loads(body or b"{}").get("status") == "ok", "liveness reports status ok")
    check(headers.get("cache-control") == "no-store", "probes are not cacheable")
    check("server" not in headers, "no Server header is sent")

    status, headers, body = fetch(base, "/api/v1/ready")
    ready = json.loads(body or b"{}")
    check(status == 200 and ready.get("status") == "ready", "readiness /api/v1/ready is ready")
    check(
        ready.get("checks") == {"database": "ok", "migrations": "ok"},
        "readiness: database reachable and migration head matches",
    )

    _, headers, _ = fetch(base, "/api/v1/health", {"X-Request-ID": PROBE_ID})
    check(headers.get("x-request-id") == PROBE_ID, "a safe inbound X-Request-ID is echoed")
    _, headers, _ = fetch(base, "/api/v1/health", {"X-Request-ID": "bad id"})
    replaced = headers.get("x-request-id", "")
    check(len(replaced) == 32 and replaced.isalnum(), "an unsafe X-Request-ID is replaced")

    status, headers, _ = fetch(base, "/api/v1/auth/me")
    check(status == 401, "an unauthenticated API call is rejected with 401")
    check(bool(headers.get("x-request-id")), "error responses carry X-Request-ID")
    return failures


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: python scripts/smoke_test.py <base-url>", file=sys.stderr)
        return 2
    failures = run(argv[1])
    print(f"{'OK' if not failures else 'FAILED'}: {len(failures)} failing check(s).")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
