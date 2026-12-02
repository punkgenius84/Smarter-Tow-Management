"""Deployment configuration check (issue #57).

``python -m app.config_check`` reads the process environment and prints every problem it
finds, then exits non-zero if there is one. It never prints a configuration *value*: only
the variable names and what's wrong. A deploy runs it before migrations and before
shifting traffic (``docs/DEPLOYMENT.md``). The app runs the same check at startup in
``staging`` and ``production`` and refuses to start on any problem.

``APP_ENV`` is strict: an unrecognized value is an error everywhere, so a typo such as
``prod`` can't silently fall back to development defaults. ``staging`` gets exactly the
same checks as ``production``.
"""

from __future__ import annotations

import hmac
import os
import sys
from collections.abc import Mapping
from urllib.parse import urlsplit

ENVIRONMENTS = ("development", "test", "staging", "production")
STRICT_ENVIRONMENTS = frozenset({"staging", "production"})
DEV_DATABASE_PASSWORD = "local_dev_only_change_me"
SECRET_KEYS = ("AUTH_RATE_LIMIT_KEY", "AUTH_CSRF_KEY", "AUTH_MFA_KEY")
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


class ConfigError(RuntimeError):
    """The environment is not valid for this APP_ENV."""


def app_env(env: Mapping[str, str] | None = None) -> str:
    """The normalized APP_ENV; raises ``ConfigError`` for an unrecognized value."""
    source = os.environ if env is None else env
    value = source.get("APP_ENV", "development").strip().lower()
    if value not in ENVIRONMENTS:
        raise ConfigError(f"APP_ENV must be one of {', '.join(ENVIRONMENTS)}.")
    return value


def is_strict(env: Mapping[str, str] | None = None) -> bool:
    return app_env(env) in STRICT_ENVIRONMENTS


def _int_in(env: Mapping[str, str], name: str, low: int, high: int, problems: list[str]) -> None:
    raw = env.get(name)
    if raw is None:
        return
    try:
        value = int(raw)
    except ValueError:
        problems.append(f"{name} must be a whole number.")
        return
    if not low <= value <= high:
        problems.append(f"{name} must be between {low} and {high}.")


def _database_url_problems(env: Mapping[str, str], name: str, problems: list[str]) -> None:
    url = env.get(name, "")
    if not url:
        problems.append(f"{name} must be set explicitly.")
        return
    parts = urlsplit(url)
    if parts.scheme != "postgresql+psycopg":
        problems.append(f"{name} must use the postgresql+psycopg driver.")
    if DEV_DATABASE_PASSWORD in url:
        problems.append(f"{name} must not use the local development password.")


def problems(env: Mapping[str, str] | None = None) -> list[str]:
    """Every configuration problem for the given environment (no values included)."""
    source = dict(os.environ if env is None else env)
    found: list[str] = []
    try:
        mode = app_env(source)
    except ConfigError as exc:
        return [str(exc)]

    _int_in(source, "DB_CONNECT_TIMEOUT", 1, 60, found)
    _int_in(source, "SESSION_IDLE_MINUTES", 5, 240, found)
    _int_in(source, "SESSION_ABSOLUTE_HOURS", 1, 24, found)
    if source.get("LOG_LEVEL", "INFO").strip().upper() not in LOG_LEVELS:
        found.append(f"LOG_LEVEL must be one of {', '.join(LOG_LEVELS)}.")
    if source.get("COOKIE_SECURE", "true").strip().lower() not in ("true", "false"):
        found.append("COOKIE_SECURE must be true or false.")

    if mode not in STRICT_ENVIRONMENTS:
        return found

    _database_url_problems(source, "DATABASE_URL", found)
    if source.get("MIGRATION_DATABASE_URL"):
        _database_url_problems(source, "MIGRATION_DATABASE_URL", found)
        if source["MIGRATION_DATABASE_URL"] == source.get("DATABASE_URL"):
            found.append(
                "MIGRATION_DATABASE_URL must use the migrator role, not the runtime DATABASE_URL."
            )
    if source.get("COOKIE_SECURE", "true").strip().lower() != "true":
        found.append("COOKIE_SECURE must be true.")

    origins = [o.strip() for o in source.get("TRUSTED_ORIGINS", "").split(",") if o.strip()]
    if not origins:
        found.append("TRUSTED_ORIGINS must list the web app's origin(s).")
    for origin in origins:
        parts = urlsplit(origin.rstrip("/"))
        if parts.scheme != "https" or not parts.hostname or "*" in origin:
            found.append("TRUSTED_ORIGINS entries must be https:// origins without wildcards.")
            break
        if parts.path or parts.query or parts.fragment:
            found.append("TRUSTED_ORIGINS entries must be bare origins (no path or query).")
            break

    keys = {name: source.get(name, "") for name in SECRET_KEYS}
    for name, value in keys.items():
        if len(value) < 32:
            found.append(f"{name} must be at least 32 characters.")
    present = [(name, value) for name, value in keys.items() if value]
    for i, (name_a, value_a) in enumerate(present):
        for name_b, value_b in present[i + 1 :]:
            if hmac.compare_digest(value_a, value_b):
                found.append(f"{name_a} and {name_b} must be different.")

    if source.get("LOG_LEVEL", "INFO").strip().upper() == "DEBUG":
        found.append("LOG_LEVEL must not be DEBUG in staging or production.")
    return found


def require_valid(env: Mapping[str, str] | None = None) -> None:
    """Raise ``ConfigError`` listing every problem (names only), or return."""
    found = problems(env)
    if found:
        raise ConfigError("Invalid configuration:\n- " + "\n- ".join(found))


def main() -> int:
    found = problems()
    if found:
        print("Configuration problems:", file=sys.stderr)
        for problem in found:
            print(f"- {problem}", file=sys.stderr)
        return 1
    print(f"Configuration OK (APP_ENV={app_env()}).")
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised via subprocess in tests
    raise SystemExit(main())
