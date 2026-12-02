"""OAuth for claude.ai and the dashboard sign-in, end to end through the HTTP app.

Google is faked (tests.conftest.FakeGoogle); everything else is real: SDK handlers, SQLite.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import sqlite3
from datetime import timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from starlette.testclient import TestClient

from food_mcp.config import Settings
from tests.conftest import PUBLIC_URL, FakeGoogle, FrozenClock

CLAUDE_CALLBACK = "https://claude.ai/api/mcp/auth_callback"
MCP_HEADERS = {"Accept": "application/json, text/event-stream"}
LIST_TOOLS = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}


def register(
    web: TestClient, redirect_uri: str = CLAUDE_CALLBACK, auth_method: str = "none"
) -> Any:
    return web.post(
        "/register",
        json={
            "redirect_uris": [redirect_uri],
            "token_endpoint_auth_method": auth_method,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "client_name": "Claude",
        },
    )


def query(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


class Flow:
    """One client going through register -> authorize -> Google -> token."""

    def __init__(
        self,
        web: TestClient,
        resource: str | None = f"{PUBLIC_URL}/mcp",
        auth_method: str = "none",
    ) -> None:
        self.web = web
        r = register(web, auth_method=auth_method)
        assert r.status_code == 201, r.text
        self.client_id: str = r.json()["client_id"]
        self.secret: dict[str, str] = (
            {"client_secret": r.json()["client_secret"]} if auth_method != "none" else {}
        )
        self.verifier = secrets.token_urlsafe(48)
        self.resource = resource

    def authorize(self) -> str:
        """Returns the Google URL the browser is sent to."""
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(self.verifier.encode()).digest())
            .rstrip(b"=")
            .decode()
        )
        params = {
            "response_type": "code",
            "client_id": self.client_id,
            "redirect_uri": CLAUDE_CALLBACK,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": "claude-state",
        }
        if self.resource:
            params["resource"] = self.resource
        r = self.web.get("/authorize", params=params, follow_redirects=False)
        assert r.status_code == 302, r.text
        return r.headers["location"]

    def callback(self, google_url: str) -> Any:
        state = query(google_url)["state"]
        return self.web.get(
            "/auth/google/callback",
            params={"state": state, "code": "google-code"},
            follow_redirects=False,
        )

    def token(self, code: str) -> Any:
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": CLAUDE_CALLBACK,
            "client_id": self.client_id,
            "code_verifier": self.verifier,
            **self.secret,
        }
        if self.resource:
            data["resource"] = self.resource
        return self.web.post("/token", data=data)

    def sign_in(self) -> dict[str, Any]:
        r = self.callback(self.authorize())
        assert r.status_code == 302, r.text
        back = query(r.headers["location"])
        assert back["state"] == "claude-state"
        t = self.token(back["code"])
        assert t.status_code == 200, t.text
        return t.json()

    def refresh(self, refresh_token: str) -> Any:
        return self.web.post(
            "/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": self.client_id,
                **self.secret,
            },
        )


def list_tools(web: TestClient, access_token: str | None) -> Any:
    headers = dict(MCP_HEADERS)
    if access_token:
        headers["Authorization"] = f"Bearer {access_token}"
    return web.post("/mcp", json=LIST_TOOLS, headers=headers)


# --- discovery and the protected endpoint -------------------------------------------


def test_metadata(web: TestClient) -> None:
    md = web.get("/.well-known/oauth-authorization-server").json()
    assert md["issuer"].rstrip("/") == PUBLIC_URL
    assert md["authorization_endpoint"] == f"{PUBLIC_URL}/authorize"
    assert md["registration_endpoint"] == f"{PUBLIC_URL}/register"
    assert "S256" in md["code_challenge_methods_supported"]
    pr = web.get("/.well-known/oauth-protected-resource/mcp").json()
    assert pr["resource"] == f"{PUBLIC_URL}/mcp"


def test_mcp_requires_token(web: TestClient) -> None:
    r = list_tools(web, None)
    assert r.status_code == 401
    assert "resource_metadata" in r.headers["www-authenticate"]
    assert list_tools(web, "made-up").status_code == 401


def test_old_secret_paths_are_gone(web: TestClient) -> None:
    assert web.post("/mcp/" + "s" * 43, json=LIST_TOOLS, headers=MCP_HEADERS).status_code == 404
    assert web.get("/dash/" + "d" * 43).status_code == 404


# --- full flow -------------------------------------------------------------------------


@pytest.mark.parametrize("resource", [f"{PUBLIC_URL}/mcp", None])
def test_sign_in_then_tools_list(web: TestClient, resource: str | None) -> None:
    tokens = Flow(web, resource).sign_in()
    assert tokens["token_type"].lower() == "bearer"
    assert tokens["expires_in"] == 3600
    r = list_tools(web, tokens["access_token"])
    assert r.status_code == 200, r.text
    assert "log_meal" in {t["name"] for t in r.json()["result"]["tools"]}


def test_token_for_another_resource_is_refused(web: TestClient) -> None:
    flow = Flow(web, "https://elsewhere.test/mcp")
    back = flow.authorize()
    assert back.startswith(CLAUDE_CALLBACK)
    assert query(back)["error"] == "invalid_target"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"email": "someone@example.com"}, "isn't allowed"),
        ({"email_verified": False}, "isn't allowed"),
        ({"aud": "another-client"}, "didn't complete"),
        ({"iss": "https://evil.test"}, "didn't complete"),
        ({"exp": 1}, "didn't complete"),
    ],
)
def test_wrong_google_account_gets_nothing(
    web: TestClient, google: FakeGoogle, db_path: str, change: dict[str, Any], message: str
) -> None:
    google.claims.update(change)
    flow = Flow(web)
    r = flow.callback(flow.authorize())
    assert r.status_code == 403
    assert message in r.text
    conn = sqlite3.connect(db_path)
    assert conn.execute("SELECT COUNT(*) FROM oauth_codes").fetchone()[0] == 0
    conn.close()


@pytest.mark.parametrize(
    "uri",
    [
        "https://evil.test/callback",
        "https://claude.ai.evil.test/api/mcp/auth_callback",
        "https://claude.ai/other",
        "http://claude.ai/api/mcp/auth_callback",
    ],
)
def test_registration_rejects_other_redirect_uris(web: TestClient, uri: str) -> None:
    r = register(web, uri)
    assert r.status_code == 400
    assert r.json()["error"] == "invalid_redirect_uri"


@pytest.mark.parametrize(
    "uri", ["http://localhost:6274/oauth/callback", "http://127.0.0.1:33418/callback"]
)
def test_registration_allows_loopback(web: TestClient, uri: str) -> None:
    assert register(web, uri).status_code == 201


def test_google_callback_is_single_use(web: TestClient) -> None:
    flow = Flow(web)
    google_url = flow.authorize()
    assert flow.callback(google_url).status_code == 302
    again = flow.callback(google_url)
    assert again.status_code == 403
    assert "expired or was already used" in again.text


def test_google_cancel(web: TestClient) -> None:
    r = web.get("/auth/google/callback", params={"error": "access_denied", "state": "x"})
    assert r.status_code == 400
    assert "cancelled" in r.text


def test_pending_login_expires(web: TestClient, real_clock: FrozenClock) -> None:
    flow = Flow(web)
    google_url = flow.authorize()
    real_clock.now += timedelta(minutes=11)
    assert flow.callback(google_url).status_code == 403


def test_code_is_single_use(web: TestClient) -> None:
    flow = Flow(web)
    r = flow.callback(flow.authorize())
    code = query(r.headers["location"])["code"]
    assert flow.token(code).status_code == 200
    again = flow.token(code)
    assert again.status_code == 400
    assert again.json()["error"] == "invalid_grant"


def test_code_expires(web: TestClient, real_clock: FrozenClock) -> None:
    flow = Flow(web)
    r = flow.callback(flow.authorize())
    real_clock.now += timedelta(minutes=6)
    assert flow.token(query(r.headers["location"])["code"]).status_code == 400


def test_wrong_pkce_verifier_fails(web: TestClient) -> None:
    flow = Flow(web)
    r = flow.callback(flow.authorize())
    flow.verifier = secrets.token_urlsafe(48)
    assert flow.token(query(r.headers["location"])["code"]).status_code == 400


# --- tokens ----------------------------------------------------------------------------


def test_access_token_expires(web: TestClient, real_clock: FrozenClock) -> None:
    tokens = Flow(web).sign_in()
    real_clock.now += timedelta(minutes=61)
    assert list_tools(web, tokens["access_token"]).status_code == 401


def test_refresh_rotates(web: TestClient) -> None:
    flow = Flow(web)
    first = flow.sign_in()
    r = flow.refresh(first["refresh_token"])
    assert r.status_code == 200, r.text
    second = r.json()
    assert second["refresh_token"] != first["refresh_token"]
    assert list_tools(web, second["access_token"]).status_code == 200
    # the old refresh token no longer works
    reused = flow.refresh(first["refresh_token"])
    assert reused.status_code == 400
    assert reused.json()["error"] == "invalid_grant"


def test_reused_refresh_token_ends_the_grant(web: TestClient) -> None:
    flow = Flow(web)
    first = flow.sign_in()
    second = flow.refresh(first["refresh_token"]).json()
    flow.refresh(first["refresh_token"])  # replay of a rotated-out token
    assert list_tools(web, second["access_token"]).status_code == 401
    assert flow.refresh(second["refresh_token"]).status_code == 400


def test_refresh_survives_after_access_expiry(web: TestClient, real_clock: FrozenClock) -> None:
    flow = Flow(web)
    tokens = flow.sign_in()
    real_clock.now += timedelta(days=30)
    r = flow.refresh(tokens["refresh_token"])
    assert r.status_code == 200, r.text
    assert list_tools(web, r.json()["access_token"]).status_code == 200


def test_revoke(web: TestClient) -> None:
    flow = Flow(web, auth_method="client_secret_post")
    tokens = flow.sign_in()
    r = web.post(
        "/revoke",
        data={"token": tokens["access_token"], "client_id": flow.client_id, **flow.secret},
    )
    assert r.status_code == 200, r.text
    assert list_tools(web, tokens["access_token"]).status_code == 401
    assert flow.refresh(tokens["refresh_token"]).status_code == 400


def test_only_hashes_are_stored(web: TestClient, db_path: str) -> None:
    flow = Flow(web)
    tokens = flow.sign_in()
    web.get("/dash", follow_redirects=False)
    conn = sqlite3.connect(db_path)
    dump = "\n".join(conn.iterdump())
    conn.close()
    assert tokens["access_token"] not in dump
    assert tokens["refresh_token"] not in dump


# --- dashboard ---------------------------------------------------------------------------


def dash_sign_in(web: TestClient) -> Any:
    r = web.get("/dash", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"].startswith("https://accounts.google.com/")
    state = query(r.headers["location"])["state"]
    return web.get(
        "/auth/google/callback", params={"state": state, "code": "g"}, follow_redirects=False
    )


def test_dashboard_sign_in_and_out(web: TestClient) -> None:
    r = dash_sign_in(web)
    assert r.status_code == 302
    assert r.headers["location"] == "/dash"
    cookie = r.headers["set-cookie"]
    for part in ("__Host-food_session=", "HttpOnly", "Secure", "SameSite=lax", "Path=/"):
        assert part.lower() in cookie.lower()

    page = web.get("/dash")
    assert page.status_code == 200
    assert "Sign out" in page.text
    assert page.headers["cache-control"] == "no-store"
    assert "form-action 'self'" in page.headers["content-security-policy"]

    out = web.post("/logout")
    assert out.status_code == 200
    assert "signed out" in out.text
    assert web.get("/dash", follow_redirects=False).status_code == 302


def test_dashboard_session_expires(web: TestClient, real_clock: FrozenClock) -> None:
    dash_sign_in(web)
    assert web.get("/dash").status_code == 200
    real_clock.now += timedelta(days=31)
    assert web.get("/dash", follow_redirects=False).status_code == 302


def test_dashboard_rejects_other_account(web: TestClient, google: FakeGoogle) -> None:
    google.claims["email"] = "someone@example.com"
    r = dash_sign_in(web)
    assert r.status_code == 403
    assert "set-cookie" not in r.headers


def test_dashboard_forged_cookie(web: TestClient) -> None:
    web.cookies.set("__Host-food_session", "forged")
    assert web.get("/dash", follow_redirects=False).status_code == 302


def test_dashboard_bad_date(web: TestClient) -> None:
    dash_sign_in(web)
    r = web.get("/dash?date=yesterday")
    assert r.status_code == 400
    assert "YYYY-MM-DD" in r.text


def test_settings_fixture_has_no_secrets_in_paths(http_settings: Settings) -> None:
    assert http_settings.public_url == PUBLIC_URL


def test_registration_is_capped_and_prunes_unused(
    web: TestClient, real_clock: FrozenClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    from food_mcp import auth

    monkeypatch.setattr(auth, "MAX_CLIENTS", 3)
    Flow(web).sign_in()  # one client with tokens: never pruned
    for _ in range(2):
        assert register(web).status_code == 201
    full = register(web)
    assert full.status_code == 400
    assert full.json()["error"] == "invalid_client_metadata"
    real_clock.now += timedelta(days=2)  # the two unused registrations go stale
    assert register(web).status_code == 201
    assert register(web).status_code == 201
    assert register(web).status_code == 400


def test_pending_sign_ins_are_capped(web: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from food_mcp import auth

    monkeypatch.setattr(auth, "MAX_PENDING", 2)
    assert web.get("/dash", follow_redirects=False).status_code == 302
    assert web.get("/dash", follow_redirects=False).status_code == 302
    r = web.get("/dash", follow_redirects=False)
    assert r.status_code == 429
    flow = Flow(web)
    back = web.get(
        "/authorize",
        params={
            "response_type": "code",
            "client_id": flow.client_id,
            "redirect_uri": CLAUDE_CALLBACK,
            "code_challenge": "x" * 43,
            "code_challenge_method": "S256",
            "state": "s",
        },
        follow_redirects=False,
    )
    assert query(back.headers["location"])["error"] == "temporarily_unavailable"
