"""HTTP layer: health check, config checks, security headers, and the menu import route.

OAuth and the dashboard are in test_oauth.py."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from food_mcp import repo
from food_mcp.config import Settings, load_settings
from food_mcp.web import create_app
from tests.conftest import IMPORT_TOKEN as TOKEN
from tests.conftest import FakeGoogle, http_env

ORIGIN = "https://dineoncampus.com"
FIXTURE = Path(__file__).parent / "fixtures" / "dineoncampus-dinner.json"


def test_health(web: TestClient) -> None:
    r = web.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


@pytest.mark.parametrize(
    ("drop", "message"),
    [
        ("FOOD_PUBLIC_URL", "FOOD_PUBLIC_URL must be set"),
        ("FOOD_ALLOWED_EMAIL", "FOOD_ALLOWED_EMAIL must be set"),
        ("FOOD_IMPORT_TOKEN", "at least 32"),
    ],
)
def test_requires_config(db_path: str, drop: str, message: str) -> None:
    env = http_env(db_path)
    del env[drop]
    with pytest.raises(ValueError, match=message):
        create_app(load_settings(env), FakeGoogle())


def test_requires_google_credentials_without_fake(db_path: str) -> None:
    with pytest.raises(ValueError, match="GOOGLE_CLIENT_ID must be set"):
        create_app(load_settings(http_env(db_path)))


@pytest.mark.parametrize("path", ["/health", "/dash", "/mcp"])
def test_security_headers_everywhere(web: TestClient, path: str) -> None:
    r = web.get(path)
    assert r.headers["strict-transport-security"] == "max-age=31536000"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "no-referrer"


def post_import(web: TestClient, token: str = TOKEN, **kw: Any) -> Any:
    return web.post(
        "/menu-import?location=main-hall",
        content=kw.pop("content", FIXTURE.read_bytes()),
        headers={"Authorization": f"Bearer {token}", "Origin": ORIGIN, **kw.pop("headers", {})},
        **kw,
    )


def test_import_stores_menu(web: TestClient, http_settings: Settings) -> None:
    r = post_import(web)
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["date"], body["meal"]) == ("2026-11-30", "Dinner")
    assert body["upserted"] > 0
    assert r.headers["access-control-allow-origin"] == ORIGIN

    from food_mcp import db

    conn = db.connect(http_settings.db_path)
    try:
        assert repo.find_menu_items(conn, "cookie", "2026-11-30", None)
    finally:
        conn.close()


@pytest.mark.parametrize("auth", [None, "Bearer wrong", f"Basic {TOKEN}", TOKEN])
def test_import_rejects_bad_token(web: TestClient, auth: str | None) -> None:
    headers = {"Origin": ORIGIN} | ({"Authorization": auth} if auth else {})
    r = web.post("/menu-import?location=main-hall", content=b"{}", headers=headers)
    assert r.status_code == 401
    assert r.headers["access-control-allow-origin"] == ORIGIN


def test_import_rejects_bad_location(web: TestClient) -> None:
    r = web.post(
        "/menu-import?location=Main Hall!",
        content=FIXTURE.read_bytes(),
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert r.status_code == 400
    assert "location" in r.json()["error"]


def test_import_rejects_bad_json_and_non_menu(web: TestClient) -> None:
    r = post_import(web, content=b"not json")
    assert r.status_code == 400
    assert "JSON" in r.json()["error"]
    r = post_import(web, content=json.dumps({"hello": 1}).encode())
    assert r.status_code == 400
    assert r.json()["error"]


def test_import_rejects_oversized_body(web: TestClient) -> None:
    r = post_import(web, content=b" " * (8 * 1024 * 1024 + 1))
    assert r.status_code == 413


def test_cors_preflight_from_allowed_origin(web: TestClient) -> None:
    r = web.options(
        "/menu-import",
        headers={
            "Origin": ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization, content-type",
        },
    )
    assert r.status_code == 204
    assert r.headers["access-control-allow-origin"] == ORIGIN
    assert "POST" in r.headers["access-control-allow-methods"]
    assert "authorization" in r.headers["access-control-allow-headers"].lower()


def test_cors_other_origin_not_allowed(web: TestClient) -> None:
    r = web.options(
        "/menu-import",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"},
    )
    assert r.status_code == 403
    assert "access-control-allow-origin" not in r.headers
    r = post_import(web, headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in r.headers
