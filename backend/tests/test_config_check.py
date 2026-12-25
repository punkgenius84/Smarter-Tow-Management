"""Deployment configuration validation (issue #57)."""

import os
import subprocess
import sys

import pytest

from app.config_check import ConfigError, app_env, problems, require_valid

STRICT_OK = {
    "APP_ENV": "production",
    "DATABASE_URL": "postgresql+psycopg://stm_app:s3cret-runtime-pw@db.internal:5432/stm",
    "MIGRATION_DATABASE_URL": "postgresql+psycopg://stm_migrator:s3cret-migrator@db.internal:5432/stm",
    "COOKIE_SECURE": "true",
    "TRUSTED_ORIGINS": "https://app.example.com",
    "AUTH_RATE_LIMIT_KEY": "r" * 40,
    "AUTH_CSRF_KEY": "c" * 40,
    "AUTH_MFA_KEY": "m" * 40,
    "LOG_LEVEL": "INFO",
}


@pytest.mark.parametrize("mode", ["development", "test", "staging", "production", " Production "])
def test_known_environments_are_accepted(mode) -> None:
    assert app_env({"APP_ENV": mode}) == mode.strip().lower()


@pytest.mark.parametrize("mode", ["prod", "dev", "stage", "", "production1"])
def test_unknown_environments_fail_closed(mode) -> None:
    with pytest.raises(ConfigError, match="APP_ENV must be one of"):
        app_env({"APP_ENV": mode})
    assert problems({"APP_ENV": mode}) == [
        "APP_ENV must be one of development, test, staging, production."
    ]


def test_local_proxies_and_sockets_are_allowed_in_strict_mode() -> None:
    # e.g. a database auth proxy sidecar on 127.0.0.1, or a Unix socket.
    for url in (
        "postgresql+psycopg://stm_app:pw@127.0.0.1:5432/stm",
        "postgresql+psycopg://stm_app:pw@/stm?host=/cloudsql/project:region:db",
    ):
        assert problems({**STRICT_OK, "DATABASE_URL": url}) == []


def test_development_defaults_pass() -> None:
    assert problems({}) == []
    assert problems({"APP_ENV": "development"}) == []


@pytest.mark.parametrize("mode", ["staging", "production"])
def test_a_complete_strict_configuration_passes(mode) -> None:
    assert problems({**STRICT_OK, "APP_ENV": mode}) == []
    require_valid({**STRICT_OK, "APP_ENV": mode})


@pytest.mark.parametrize("mode", ["staging", "production"])
@pytest.mark.parametrize(
    "change, expected",
    [
        ({"DATABASE_URL": None}, "DATABASE_URL must be set explicitly."),
        (
            {"DATABASE_URL": "postgresql+psycopg://smarter_tow:local_dev_only_change_me@db:5432/x"},
            "DATABASE_URL must not use the local development password.",
        ),
        (
            {"DATABASE_URL": "postgres://u:p@db.internal/stm"},
            "DATABASE_URL must use the postgresql+psycopg driver.",
        ),
        (
            {"MIGRATION_DATABASE_URL": STRICT_OK["DATABASE_URL"]},
            "MIGRATION_DATABASE_URL must connect as the STM_MIGRATOR_ROLE role.",
        ),
        ({"COOKIE_SECURE": "false"}, "COOKIE_SECURE must be true."),
        ({"TRUSTED_ORIGINS": None}, "TRUSTED_ORIGINS must list the web app's origin(s)."),
        (
            {"TRUSTED_ORIGINS": "http://app.example.com"},
            "TRUSTED_ORIGINS entries must be https:// origins without wildcards.",
        ),
        (
            {"TRUSTED_ORIGINS": "https://*.example.com"},
            "TRUSTED_ORIGINS entries must be https:// origins without wildcards.",
        ),
        (
            {"TRUSTED_ORIGINS": "https://app.example.com/login"},
            "TRUSTED_ORIGINS entries must be bare origins (no path or query).",
        ),
        ({"AUTH_MFA_KEY": "short"}, "AUTH_MFA_KEY must be at least 32 characters."),
        ({"AUTH_CSRF_KEY": None}, "AUTH_CSRF_KEY must be at least 32 characters."),
        (
            {"AUTH_MFA_KEY": "c" * 40},
            "AUTH_CSRF_KEY and AUTH_MFA_KEY must be different.",
        ),
        ({"LOG_LEVEL": "DEBUG"}, "LOG_LEVEL must not be DEBUG in staging or production."),
    ],
)
def test_strict_environments_report_each_problem(mode, change, expected) -> None:
    env = {**STRICT_OK, "APP_ENV": mode}
    for name, value in change.items():
        if value is None:
            env.pop(name, None)
        else:
            env[name] = value
    assert expected in problems(env)


@pytest.mark.parametrize(
    "change, expected",
    [
        ({"DB_CONNECT_TIMEOUT": "five"}, "DB_CONNECT_TIMEOUT must be a whole number."),
        ({"DB_CONNECT_TIMEOUT": "0"}, "DB_CONNECT_TIMEOUT must be between 1 and 60."),
        ({"SESSION_IDLE_MINUTES": "1000"}, "SESSION_IDLE_MINUTES must be between 5 and 240."),
        ({"LOG_LEVEL": "LOUD"}, "LOG_LEVEL must be one of DEBUG, INFO, WARNING, ERROR, CRITICAL."),
        ({"COOKIE_SECURE": "yes"}, "COOKIE_SECURE must be true or false."),
    ],
)
def test_value_formats_are_checked_in_every_environment(change, expected) -> None:
    assert expected in problems({"APP_ENV": "development", **change})


def test_problems_never_contain_configuration_values() -> None:
    env = {
        **STRICT_OK,
        "DATABASE_URL": "postgres://runtime-user:hunter2@localhost/stm",
        "AUTH_MFA_KEY": "tooshort-secret",
        "AUTH_CSRF_KEY": "tooshort-secret",
        "TRUSTED_ORIGINS": "http://leaky.example",
    }
    text = "\n".join(problems(env))
    assert len(problems(env)) >= 4
    for value in ("hunter2", "runtime-user", "tooshort-secret", "leaky.example", "r" * 40):
        assert value not in text


def _run(
    module_code: list[str], env_overrides: dict[str, str | None]
) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("APP_ENV",))}
    for name, value in env_overrides.items():
        if value is None:
            env.pop(name, None)
        else:
            env[name] = value
    return subprocess.run([sys.executable, *module_code], env=env, capture_output=True, text=True)


def test_cli_reports_problems_and_exit_codes() -> None:
    ok = _run(["-m", "app.config_check"], {**STRICT_OK})
    assert ok.returncode == 0, ok.stderr
    assert ok.stdout.strip() == "Configuration OK for release (APP_ENV=production)."
    bad = _run(["-m", "app.config_check"], {**STRICT_OK, "AUTH_MFA_KEY": "x", "DATABASE_URL": None})
    assert bad.returncode == 1
    assert "AUTH_MFA_KEY must be at least 32 characters." in bad.stderr
    assert "DATABASE_URL must be set explicitly." in bad.stderr
    assert "s3cret" not in bad.stderr + bad.stdout


def test_the_app_refuses_unknown_app_env_at_import() -> None:
    result = _run(["-c", "import app.auth"], {"APP_ENV": "prod"})
    assert result.returncode != 0
    assert "APP_ENV must be one of" in result.stderr


@pytest.mark.parametrize("mode", ["staging", "production"])
def test_strict_environments_never_fall_back_to_the_dev_database(mode) -> None:
    probe = "import app.db as d; print(d.DATABASE_URL)"
    result = _run(["-c", probe], {**STRICT_OK, "APP_ENV": mode, "DATABASE_URL": None})
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().endswith("database-url-not-set.invalid/unset")
    assert "localhost" not in result.stdout and "local_dev_only" not in result.stdout


@pytest.mark.parametrize("mode", ["staging", "production"])
def test_the_web_app_refuses_to_start_without_database_url(mode) -> None:
    start = (
        "from fastapi.testclient import TestClient\n"
        "from app.main import app\n"
        "with TestClient(app): pass\n"
    )
    result = _run(["-c", start], {**STRICT_OK, "APP_ENV": mode, "DATABASE_URL": None})
    assert result.returncode != 0
    assert "DATABASE_URL must be set explicitly." in result.stderr


def test_strict_migrations_require_the_migrator_url() -> None:
    result = _run(["-m", "alembic", "current"], {**STRICT_OK, "MIGRATION_DATABASE_URL": None})
    assert result.returncode != 0
    assert "MIGRATION_DATABASE_URL must be set" in result.stderr


def test_staging_enforces_the_same_auth_key_checks_as_production() -> None:
    result = _run(
        ["-c", "import app.auth"], {**STRICT_OK, "APP_ENV": "staging", "AUTH_MFA_KEY": "x"}
    )
    assert result.returncode != 0
    assert "Staging and production require" in result.stderr


# --- Review of PR #59: the release preflight must require the migrator URL and check roles.


@pytest.mark.parametrize("mode", ["staging", "production"])
def test_release_preflight_requires_the_migration_url(mode) -> None:
    env = {**STRICT_OK, "APP_ENV": mode, "MIGRATION_DATABASE_URL": None}
    env = {k: v for k, v in env.items() if v is not None}
    assert "MIGRATION_DATABASE_URL must be set explicitly." in problems(env)
    assert "MIGRATION_DATABASE_URL must be set explicitly." in problems(env, "migrate")
    # The web process must not need the migrator's credentials (ADR-0007).
    assert problems(env, "web") == []


def test_cli_release_preflight_reports_a_missing_migration_url() -> None:
    result = _run(["-m", "app.config_check"], {**STRICT_OK, "MIGRATION_DATABASE_URL": None})
    assert result.returncode == 1
    assert "MIGRATION_DATABASE_URL must be set explicitly." in result.stderr
    assert "Configuration OK" not in result.stdout
    web = _run(
        ["-m", "app.config_check", "--for", "web"], {**STRICT_OK, "MIGRATION_DATABASE_URL": None}
    )
    assert web.returncode == 0, web.stderr
    assert web.stdout.strip() == "Configuration OK for web (APP_ENV=production)."


def test_cli_rejects_an_unknown_purpose() -> None:
    result = _run(["-m", "app.config_check", "--for", "everything"], {**STRICT_OK})
    assert result.returncode == 2


def test_migrate_preflight_skips_web_settings_but_requires_the_runtime_url_only_if_set() -> None:
    env = {
        "APP_ENV": "production",
        "MIGRATION_DATABASE_URL": STRICT_OK["MIGRATION_DATABASE_URL"],
    }
    assert problems(env, "migrate") == []
    assert "DATABASE_URL must be set explicitly." in problems(env, "web")


@pytest.mark.parametrize(
    "change, expected",
    [
        (
            {"DATABASE_URL": "postgresql+psycopg://stm_migrator:pw@db.internal/stm"},
            "DATABASE_URL must connect as the STM_APP_ROLE role.",
        ),
        (
            {"MIGRATION_DATABASE_URL": "postgresql+psycopg://stm_app:other-pw@db.internal/stm"},
            "MIGRATION_DATABASE_URL must connect as the STM_MIGRATOR_ROLE role.",
        ),
        (
            # Same user under both names, even with different passwords and hosts.
            {
                "STM_APP_ROLE": "stm_shared",
                "STM_MIGRATOR_ROLE": "stm_shared",
                "DATABASE_URL": "postgresql+psycopg://stm_shared:a@db1.internal/stm",
                "MIGRATION_DATABASE_URL": "postgresql+psycopg://stm_shared:b@db2.internal/stm",
            },
            "STM_APP_ROLE and STM_MIGRATOR_ROLE must be different roles.",
        ),
        (
            {
                "STM_APP_ROLE": "stm_shared",
                "STM_MIGRATOR_ROLE": "stm_shared",
                "DATABASE_URL": "postgresql+psycopg://stm_shared:a@db1.internal/stm",
                "MIGRATION_DATABASE_URL": "postgresql+psycopg://stm_shared:b@db2.internal/stm",
            },
            "MIGRATION_DATABASE_URL must use the migrator role, not the runtime DATABASE_URL's.",
        ),
        (
            {"DATABASE_URL": "postgresql+psycopg://db.internal/stm"},
            "DATABASE_URL must name a database user.",
        ),
    ],
)
def test_database_urls_must_use_the_expected_distinct_roles(change, expected) -> None:
    found = problems({**STRICT_OK, **change})
    assert expected in found
    assert not any("pw" in p or ":a@" in p for p in found)


def test_custom_role_names_are_honoured() -> None:
    env = {
        **STRICT_OK,
        "STM_APP_ROLE": "tow_runtime",
        "STM_MIGRATOR_ROLE": "tow_owner",
        "DATABASE_URL": "postgresql+psycopg://tow_runtime:pw1@db.internal/stm",
        "MIGRATION_DATABASE_URL": "postgresql+psycopg://tow_owner:pw2@db.internal/stm",
    }
    assert problems(env) == []


def test_role_checks_work_for_unix_socket_and_proxy_urls() -> None:
    env = {
        **STRICT_OK,
        "DATABASE_URL": "postgresql+psycopg://stm_app:pw@/stm?host=/cloudsql/p:r:db",
        "MIGRATION_DATABASE_URL": "postgresql+psycopg://stm_migrator:pw2@/stm?host=/tmp&port=5433",
    }
    assert problems(env) == []
    env["DATABASE_URL"] = "postgresql+psycopg://stm_migrator:pw@127.0.0.1:6432/stm"
    assert "DATABASE_URL must connect as the STM_APP_ROLE role." in problems(env)


@pytest.mark.parametrize("mode", ["staging", "production"])
def test_strict_environments_serve_no_api_docs(mode) -> None:
    probe = (
        "from fastapi.testclient import TestClient\n"
        "from app.main import app\n"
        "client = TestClient(app)\n"
        "print(app.docs_url, app.redoc_url, app.openapi_url)\n"
        "print(*(client.get(p).status_code for p in ('/docs', '/redoc', '/openapi.json')))\n"
    )
    result = _run(["-c", probe], {**STRICT_OK, "APP_ENV": mode})
    assert result.returncode == 0, result.stderr
    lines = result.stdout.strip().splitlines()
    assert lines[-2] == "None None None"
    assert lines[-1] == "404 404 404"


def test_development_keeps_the_api_docs() -> None:
    from app.main import api_docs_urls

    assert api_docs_urls(False)["openapi_url"] == "/openapi.json"
    assert set(api_docs_urls(True).values()) == {None}
