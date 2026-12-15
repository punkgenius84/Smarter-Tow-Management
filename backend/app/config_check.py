"""Deployment configuration check (issue #57).

``python -m app.config_check`` reads the process environment and prints every problem it
finds, then exits non-zero if there is one. It never prints a configuration *value*: only
the variable names and what's wrong. A deploy runs it before migrations and before
shifting traffic (``docs/DEPLOYMENT.md``). The app runs the same check at startup in
``staging`` and ``production`` and refuses to start on any problem.

``APP_ENV`` is strict: an unrecognized value is an error everywhere, so a typo such as
``prod`` can't silently fall back to development defaults. ``staging`` gets exactly the
same checks as ``production``. Use ``--for web`` or ``--for migrate`` to check a single
process's environment; the default (``release``) checks the whole release environment.
"""

from __future__ import annotations

import argparse
import hmac
import os
import sys
from collections.abc import Mapping
from urllib.parse import urlsplit

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

ENVIRONMENTS = ("development", "test", "staging", "production")
STRICT_ENVIRONMENTS = frozenset({"staging", "production"})
PURPOSES = ("release", "web", "migrate")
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


def _database_url_problems(
    env: Mapping[str, str], name: str, role_variable: str, expected_user: str, problems: list[str]
) -> str | None:
    """Check one database URL; return its username (or None) for the cross-role checks."""
    url = env.get(name, "")
    if not url:
        problems.append(f"{name} must be set explicitly.")
        return None
    parts = urlsplit(url)
    if parts.scheme != "postgresql+psycopg":
        problems.append(f"{name} must use the postgresql+psycopg driver.")
    if DEV_DATABASE_PASSWORD in url:
        problems.append(f"{name} must not use the local development password.")
    try:
        # SQLAlchemy's parser handles host-less Unix-socket URLs (``@/db?host=/path``).
        username = make_url(url).username
    except ArgumentError:
        problems.append(f"{name} is not a valid database URL.")
        return None
    if not username:
        problems.append(f"{name} must name a database user.")
    elif username != expected_user:
        problems.append(f"{name} must connect as the {role_variable} role.")
    return username


MAIL_PROVIDERS = ("disabled", "resend", "console", "memory")


def _mail_problems(source: Mapping[str, str], origins: list[str]) -> list[str]:
    """Strict environments: mail is off unless MAIL_PROVIDER=resend is fully configured.

    Leaving ``MAIL_PROVIDER`` unset (or ``disabled``) is allowed, so an existing deployment
    keeps starting; password and PIN recovery by email simply stay unavailable there.
    """
    found: list[str] = []
    provider = source.get("MAIL_PROVIDER", "disabled").strip().lower() or "disabled"
    if provider not in MAIL_PROVIDERS:
        return [f"MAIL_PROVIDER must be one of {', '.join(MAIL_PROVIDERS)}."]
    if provider in ("console", "memory"):
        return ["MAIL_PROVIDER console and memory are for development and tests only."]
    if provider != "resend":
        return found
    if len(source.get("RESEND_API_KEY", "")) < 20:
        found.append("RESEND_API_KEY must be set when MAIL_PROVIDER is resend.")
    sender = source.get("RESEND_FROM_EMAIL", "").strip()
    if "@" not in sender or any(ch in sender for ch in "\r\n"):
        found.append("RESEND_FROM_EMAIL must be a sender address on your verified domain.")
    base = source.get("APP_BASE_URL", "").strip().rstrip("/")
    parts = urlsplit(base)
    if parts.scheme != "https" or not parts.hostname or parts.path or parts.query:
        found.append("APP_BASE_URL must be the web app's https:// origin.")
    elif base not in {o.rstrip("/") for o in origins}:
        found.append("APP_BASE_URL must be one of TRUSTED_ORIGINS.")
    return found


def problems(env: Mapping[str, str] | None = None, purpose: str = "release") -> list[str]:
    """Every configuration problem for the given environment (no values included).

    ``purpose`` says which process the settings are for (strict environments only):

    - ``release`` (the CLI default): the whole release environment. Requires both the
      runtime and the migrator database URLs plus every web setting.
    - ``web``: the web process. Requires the runtime URL only, so the web process never
      needs the migrator's credentials (ADR-0007).
    - ``migrate``: the migration job. Requires the migrator URL; web settings are skipped.

    Every URL that is present is checked, whatever the purpose.
    """
    if purpose not in PURPOSES:
        raise ValueError(f"purpose must be one of {', '.join(PURPOSES)}")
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

    app_role = source.get("STM_APP_ROLE", "stm_app")
    migrator_role = source.get("STM_MIGRATOR_ROLE", "stm_migrator")
    if app_role == migrator_role:
        found.append("STM_APP_ROLE and STM_MIGRATOR_ROLE must be different roles.")
    runtime_user = migrator_user = None
    if purpose in ("web", "release") or source.get("DATABASE_URL"):
        runtime_user = _database_url_problems(
            source, "DATABASE_URL", "STM_APP_ROLE", app_role, found
        )
    if purpose in ("migrate", "release") or source.get("MIGRATION_DATABASE_URL"):
        migrator_user = _database_url_problems(
            source, "MIGRATION_DATABASE_URL", "STM_MIGRATOR_ROLE", migrator_role, found
        )
    if runtime_user and runtime_user == migrator_user:
        found.append(
            "MIGRATION_DATABASE_URL must use the migrator role, not the runtime DATABASE_URL's."
        )
    if source.get("LOG_LEVEL", "INFO").strip().upper() == "DEBUG":
        found.append("LOG_LEVEL must not be DEBUG in staging or production.")
    if purpose == "migrate":
        # The migration job doesn't serve HTTP; web-only settings don't apply to it.
        return found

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

    found.extend(_mail_problems(source, origins))

    keys = {name: source.get(name, "") for name in SECRET_KEYS}
    for name, value in keys.items():
        if len(value) < 32:
            found.append(f"{name} must be at least 32 characters.")
    present = [(name, value) for name, value in keys.items() if value]
    for i, (name_a, value_a) in enumerate(present):
        for name_b, value_b in present[i + 1 :]:
            if hmac.compare_digest(value_a, value_b):
                found.append(f"{name_a} and {name_b} must be different.")

    return found


def require_valid(env: Mapping[str, str] | None = None, purpose: str = "release") -> None:
    """Raise ``ConfigError`` listing every problem (names only), or return."""
    found = problems(env, purpose)
    if found:
        raise ConfigError("Invalid configuration:\n- " + "\n- ".join(found))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.config_check",
        description="Check deployment configuration. Prints problems, never values.",
    )
    parser.add_argument(
        "--for",
        dest="purpose",
        choices=PURPOSES,
        default="release",
        help="which process to check for (default: release = everything)",
    )
    purpose = parser.parse_args(argv).purpose
    found = problems(purpose=purpose)
    if found:
        print("Configuration problems:", file=sys.stderr)
        for problem in found:
            print(f"- {problem}", file=sys.stderr)
        return 1
    print(f"Configuration OK for {purpose} (APP_ENV={app_env()}).")
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised via subprocess in tests
    raise SystemExit(main())
