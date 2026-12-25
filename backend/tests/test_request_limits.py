"""Request body size caps (``app.request_limits``): refused before the body is read."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app import request_limits
from app.main import app
from app.request_limits import (
    DEFAULT_LIMIT,
    MIB,
    SMALL_FORM_LIMIT,
    RequestBodyLimit,
    limit_for,
)
from tests.test_api import ORIGIN


class Body(BaseModel):
    text: str


def _tiny_app() -> FastAPI:
    tiny = FastAPI()
    seen: list[int] = []

    @tiny.post("/api/v1/things")
    def things(body: Body) -> dict:
        seen.append(len(body.text))
        return {"length": len(body.text)}

    tiny.add_middleware(RequestBodyLimit)
    tiny.state.seen = seen
    return tiny


def test_caps_follow_the_route() -> None:
    company = "/api/v1/companies/00000000-0000-0000-0000-000000000001"
    assert limit_for("POST", "/api/v1/auth/login") == SMALL_FORM_LIMIT
    assert limit_for("POST", "/api/v1/auth/password-reset/request") == SMALL_FORM_LIMIT
    assert limit_for("POST", "/api/v1/invites/accept") == SMALL_FORM_LIMIT
    assert limit_for("POST", f"{company}/jobs/abc/attachments") == 12 * MIB
    assert limit_for("PUT", f"{company}/branding/logo") == 3 * MIB
    for path in ("customers/import", "customers/import/read", "calls/import/preview"):
        assert limit_for("POST", f"{company}/{path}") == 5 * MIB
    assert limit_for("POST", f"{company}/jobs") == DEFAULT_LIMIT
    assert limit_for("PATCH", f"{company}/branding/logo") == DEFAULT_LIMIT
    # Each upload cap leaves room for the largest file the service accepts, base64-encoded.
    from app.company_profile import LOGO_MAX_UPLOAD_BYTES
    from app.data_import import MAX_FILE_BYTES
    from app.field_models import MAX_ATTACHMENT_BYTES

    assert MAX_ATTACHMENT_BYTES * 4 // 3 + 64 * 1024 < 12 * MIB
    assert LOGO_MAX_UPLOAD_BYTES * 4 // 3 + 64 * 1024 < 3 * MIB
    assert MAX_FILE_BYTES * 4 // 3 + 64 * 1024 < 5 * MIB


def test_a_declared_oversize_body_is_refused_before_the_route_runs(monkeypatch) -> None:
    monkeypatch.setattr(request_limits, "DEFAULT_LIMIT", 1000)
    tiny = _tiny_app()
    client = TestClient(tiny)
    ok = client.post("/api/v1/things", json={"text": "a" * 500})
    assert ok.status_code == 200
    too_big = client.post("/api/v1/things", json={"text": "a" * 2000})
    assert too_big.status_code == 413
    assert too_big.json() == {"detail": "The request is too large."}
    assert tiny.state.seen == [500]


def test_a_body_without_a_length_is_counted_as_it_arrives(monkeypatch) -> None:
    monkeypatch.setattr(request_limits, "DEFAULT_LIMIT", 1000)
    tiny = _tiny_app()
    client = TestClient(tiny)

    def chunks(total: int):
        yield b'{"text": "'
        for _ in range(total // 100):
            yield b"a" * 100
        yield b'"}'

    small = client.post(
        "/api/v1/things", content=chunks(500), headers={"content-type": "application/json"}
    )
    assert small.status_code == 200
    big = client.post(
        "/api/v1/things", content=chunks(5000), headers={"content-type": "application/json"}
    )
    assert big.status_code == 413
    assert tiny.state.seen == [500]


def test_sign_in_refuses_an_oversize_body_with_the_usual_headers() -> None:
    client = TestClient(app, base_url=ORIGIN)
    response = client.post(
        "/api/v1/auth/login",
        json={"email": "someone@example.test", "password": "x" * (SMALL_FORM_LIMIT + 1)},
        headers={"origin": ORIGIN},
    )
    assert response.status_code == 413
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
