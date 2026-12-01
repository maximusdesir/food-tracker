"""OAuth for claude.ai and sign-in for the dashboard, with Google as the only identity check.

The MCP SDK serves the OAuth endpoints (metadata, /register, /authorize, /token, /revoke) and
calls FoodOAuthProvider for storage and decisions. Everything is kept in SQLite because the Fly
machine sleeps, and every secret (state, code, token, session) is stored only as a SHA-256 hash.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Literal, cast
from urllib.parse import urlencode, urlsplit

import httpx2
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyUrl

from food_mcp import db, timeutil
from food_mcp.db import transaction

log = logging.getLogger(__name__)

SCOPE = "food"
ACCESS_TTL = 60 * 60
REFRESH_TTL = 90 * 24 * 60 * 60
CODE_TTL = 5 * 60
PENDING_TTL = 10 * 60
SESSION_TTL = 30 * 24 * 60 * 60
# Registration and sign-in starts are open to anyone, so cap what strangers can make us store.
MAX_CLIENTS = 50
UNUSED_CLIENT_TTL = 24 * 60 * 60
MAX_PENDING = 200

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_ISSUERS = ("https://accounts.google.com", "accounts.google.com")

_CLAUDE_CALLBACK_HOSTS = ("claude.ai", "claude.com")
_CLAUDE_CALLBACK_PATH = "/api/mcp/auth_callback"
_LOOPBACK_HOSTS = ("localhost", "127.0.0.1")

PendingKind = Literal["mcp", "dashboard"]


class LoginError(Exception):
    """A sign-in that must stop. The message is shown to the person signing in."""


class TooManyPending(LoginError):
    """Too many sign-ins in flight; someone is probably hammering /dash or /authorize."""


def new_secret() -> str:
    return secrets.token_urlsafe(32)


def hash_secret(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def redirect_uri_allowed(uri: str) -> bool:
    """claude.ai's callback, or a loopback address (Claude Code, MCP Inspector)."""
    parts = urlsplit(uri)
    host = (parts.hostname or "").lower()
    if parts.scheme == "https" and host in _CLAUDE_CALLBACK_HOSTS:
        return parts.port is None and parts.path == _CLAUDE_CALLBACK_PATH
    return parts.scheme == "http" and host in _LOOPBACK_HOSTS


# --- Google ------------------------------------------------------------------


@dataclass(frozen=True)
class GoogleClient:
    client_id: str
    client_secret: str
    redirect_uri: str

    def authorize_url(self, state: str) -> str:
        query = urlencode(
            {
                "client_id": self.client_id,
                "redirect_uri": self.redirect_uri,
                "response_type": "code",
                "scope": "openid email",
                "state": state,
                "prompt": "select_account",
            }
        )
        return f"{GOOGLE_AUTH_URL}?{query}"

    async def exchange(self, code: str) -> dict[str, Any]:
        """Trade Google's code for ID-token claims.

        The ID token comes straight from Google's token endpoint over TLS, which OpenID Connect
        Core 3.1.3.7 accepts in place of checking its signature.
        """
        async with httpx2.AsyncClient(timeout=10) as client:
            r = await client.post(
                GOOGLE_TOKEN_URL,
                data={
                    "code": code,
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "redirect_uri": self.redirect_uri,
                    "grant_type": "authorization_code",
                },
            )
        if r.status_code != 200:
            log.warning("google token exchange failed with status %s", r.status_code)
            raise LoginError("Google sign-in didn't complete. Try again.")
        id_token = str(r.json().get("id_token", ""))
        try:
            payload = id_token.split(".")[1]
            claims: Any = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        except (IndexError, ValueError) as e:
            raise LoginError("Google sign-in didn't complete. Try again.") from e
        if not isinstance(claims, dict):
            raise LoginError("Google sign-in didn't complete. Try again.")
        return cast(dict[str, Any], claims)


def check_identity(claims: dict[str, Any], client_id: str, allowed_email: str) -> str:
    """Return Google's subject id if these claims are the allowed account; else LoginError."""
    verified = claims.get("email_verified") in (True, "true")
    email = str(claims.get("email", "")).lower()
    exp = claims.get("exp")
    if (
        claims.get("aud") != client_id
        or claims.get("iss") not in GOOGLE_ISSUERS
        or not isinstance(exp, int | float)
        or exp < timeutil.now_epoch()
        or not claims.get("sub")
    ):
        log.warning("login rejected: invalid id token claims")
        raise LoginError("Google sign-in didn't complete. Try again.")
    if not verified or email != allowed_email.lower():
        log.warning("login rejected: account not allowed")
        raise LoginError("This Google account isn't allowed here.")
    return str(claims["sub"])


# --- storage -------------------------------------------------------------------


def purge_expired(conn: sqlite3.Connection) -> None:
    now = timeutil.now_epoch()
    with transaction(conn):
        for table in ("auth_pending", "oauth_codes", "oauth_tokens", "sessions"):
            conn.execute(f"DELETE FROM {table} WHERE expires_at < ?", (now,))


def put_pending(conn: sqlite3.Connection, kind: PendingKind, params: dict[str, Any]) -> str:
    state = new_secret()
    with transaction(conn):
        waiting = conn.execute(
            "SELECT COUNT(*) FROM auth_pending WHERE expires_at >= ?", (timeutil.now_epoch(),)
        ).fetchone()[0]
        if waiting >= MAX_PENDING:
            raise TooManyPending("Too many sign-ins in progress. Wait a few minutes and retry.")
        conn.execute(
            "INSERT INTO auth_pending (state_hash, kind, params_json, expires_at)"
            " VALUES (?, ?, ?, ?)",
            (hash_secret(state), kind, json.dumps(params), timeutil.now_epoch() + PENDING_TTL),
        )
    return state


def take_pending(conn: sqlite3.Connection, state: str) -> tuple[PendingKind, dict[str, Any]] | None:
    """Single use: the row is deleted whether or not it has expired."""
    with transaction(conn):
        row = conn.execute(
            "DELETE FROM auth_pending WHERE state_hash = ? RETURNING kind, params_json, expires_at",
            (hash_secret(state),),
        ).fetchone()
    if row is None or row["expires_at"] < timeutil.now_epoch():
        return None
    return cast(PendingKind, row["kind"]), json.loads(row["params_json"])


def create_session(conn: sqlite3.Connection, subject: str) -> str:
    token = new_secret()
    with transaction(conn):
        conn.execute(
            "INSERT INTO sessions (token_hash, subject, created_at, expires_at)"
            " VALUES (?, ?, ?, ?)",
            (hash_secret(token), subject, timeutil.now_store(), timeutil.now_epoch() + SESSION_TTL),
        )
    return token


def get_session(conn: sqlite3.Connection, token: str) -> str | None:
    row = conn.execute(
        "SELECT subject FROM sessions WHERE token_hash = ? AND expires_at >= ?",
        (hash_secret(token), timeutil.now_epoch()),
    ).fetchone()
    return None if row is None else str(row["subject"])


def delete_session(conn: sqlite3.Connection, token: str) -> None:
    with transaction(conn):
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (hash_secret(token),))


# --- provider ----------------------------------------------------------------------


@dataclass(frozen=True)
class LoginResult:
    redirect_url: str
    session_token: str | None = None  # set for dashboard logins


class FoodOAuthProvider(
    OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]
):
    """OAuthAuthorizationServerProvider backed by SQLite, with Google as the login step."""

    def __init__(
        self, db_path: str, resource_url: str, google: GoogleClient, allowed_email: str
    ) -> None:
        self.db_path = db_path
        self.resource_url = resource_url.rstrip("/")
        self.google = google
        self.allowed_email = allowed_email

    def _conn(self) -> closing[sqlite3.Connection]:
        # Plain closing(), not a @contextmanager generator: the SDK's error types are frozen
        # dataclasses, and a generator context manager fails assigning their __traceback__.
        return closing(db.connect(self.db_path))

    # clients

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT info_json FROM oauth_clients WHERE client_id = ?", (client_id,)
            ).fetchone()
        return None if row is None else OAuthClientInformationFull.model_validate_json(row[0])

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        uris = [str(u) for u in client_info.redirect_uris or []]
        bad = [u for u in uris if not redirect_uri_allowed(u)]
        if not uris or bad:
            raise RegistrationError(
                "invalid_redirect_uri", "redirect URI must be claude.ai's callback or loopback"
            )
        assert client_info.client_id is not None
        with self._conn() as conn:
            with transaction(conn):
                # Drop registrations that never got a token within a day (abandoned or junk).
                conn.execute(
                    "DELETE FROM oauth_clients WHERE created_at < ? AND client_id NOT IN"
                    " (SELECT client_id FROM oauth_tokens)",
                    (timeutil.to_store(timeutil.now_utc() - timedelta(seconds=UNUSED_CLIENT_TTL)),),
                )
                count = conn.execute("SELECT COUNT(*) FROM oauth_clients").fetchone()[0]
            if count >= MAX_CLIENTS:
                raise RegistrationError("invalid_client_metadata", "too many registered clients")
            with transaction(conn):
                conn.execute(
                    "INSERT INTO oauth_clients (client_id, info_json, created_at) VALUES (?, ?, ?)",
                    (client_info.client_id, client_info.model_dump_json(), timeutil.now_store()),
                )

    # authorization

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        assert client.client_id is not None
        if params.resource and params.resource.rstrip("/") != self.resource_url:
            raise AuthorizeError("invalid_target", "this server only issues tokens for its /mcp")
        pending = {
            "client_id": client.client_id,
            "redirect_uri": str(params.redirect_uri),
            "redirect_uri_provided_explicitly": params.redirect_uri_provided_explicitly,
            "code_challenge": params.code_challenge,
            "state": params.state,
            "resource": params.resource,
        }
        with self._conn() as conn:
            purge_expired(conn)
            try:
                state = put_pending(conn, "mcp", pending)
            except TooManyPending as e:
                raise AuthorizeError("temporarily_unavailable", str(e)) from e
        return self.google.authorize_url(state)

    def start_dashboard_login(self) -> str:
        with self._conn() as conn:
            purge_expired(conn)
            state = put_pending(conn, "dashboard", {})
        return self.google.authorize_url(state)

    async def complete_login(self, state: str, code: str) -> LoginResult:
        """Google called back. Check the account, then finish whichever login was pending."""
        with self._conn() as conn:
            pending = take_pending(conn, state)
        if pending is None:
            raise LoginError("This sign-in link expired or was already used. Start again.")
        kind, params = pending
        claims = await self.google.exchange(code)
        subject = check_identity(claims, self.google.client_id, self.allowed_email)

        with self._conn() as conn:
            if kind == "dashboard":
                return LoginResult("/dash", session_token=create_session(conn, subject))
            code_value = new_secret()
            with transaction(conn):
                conn.execute(
                    "INSERT INTO oauth_codes (code_hash, client_id, params_json, expires_at)"
                    " VALUES (?, ?, ?, ?)",
                    (
                        hash_secret(code_value),
                        params["client_id"],
                        json.dumps({**params, "subject": subject}),
                        timeutil.now_epoch() + CODE_TTL,
                    ),
                )
        return LoginResult(
            construct_redirect_uri(params["redirect_uri"], code=code_value, state=params["state"])
        )

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT client_id, params_json, expires_at FROM oauth_codes WHERE code_hash = ?",
                (hash_secret(authorization_code),),
            ).fetchone()
        if (
            row is None
            or row["client_id"] != client.client_id
            or row["expires_at"] < timeutil.now_epoch()
        ):
            return None
        p = json.loads(row["params_json"])
        return AuthorizationCode(
            code=authorization_code,
            scopes=[SCOPE],
            expires_at=float(row["expires_at"]),
            client_id=p["client_id"],
            code_challenge=p["code_challenge"],
            redirect_uri=AnyUrl(p["redirect_uri"]),
            redirect_uri_provided_explicitly=p["redirect_uri_provided_explicitly"],
            resource=p["resource"],
            subject=p["subject"],
        )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        with self._conn() as conn:
            with transaction(conn):
                used = conn.execute(
                    "DELETE FROM oauth_codes WHERE code_hash = ?",
                    (hash_secret(authorization_code.code),),
                ).rowcount
            if used != 1:
                raise TokenError("invalid_grant", "authorization code already used")
            assert authorization_code.subject is not None
            return self._issue(
                conn,
                family=new_secret(),
                client_id=authorization_code.client_id,
                resource=authorization_code.resource,
                subject=authorization_code.subject,
            )

    # tokens

    def _issue(
        self,
        conn: sqlite3.Connection,
        *,
        family: str,
        client_id: str,
        resource: str | None,
        subject: str,
    ) -> OAuthToken:
        access, refresh = new_secret(), new_secret()
        now = timeutil.now_epoch()
        with transaction(conn):
            for raw, kind, ttl in (
                (access, "access", ACCESS_TTL),
                (refresh, "refresh", REFRESH_TTL),
            ):
                conn.execute(
                    "INSERT INTO oauth_tokens (token_hash, kind, family, client_id, scopes,"
                    " resource, subject, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        hash_secret(raw),
                        kind,
                        family,
                        client_id,
                        SCOPE,
                        resource,
                        subject,
                        now + ttl,
                    ),
                )
        purge_expired(conn)
        return OAuthToken(
            access_token=access,
            token_type="Bearer",
            expires_in=ACCESS_TTL,
            scope=SCOPE,
            refresh_token=refresh,
        )

    def _token_row(self, conn: sqlite3.Connection, token: str, kind: str) -> sqlite3.Row | None:
        return conn.execute(
            "SELECT * FROM oauth_tokens WHERE token_hash = ? AND kind = ?",
            (hash_secret(token), kind),
        ).fetchone()

    def _revoke_family(self, conn: sqlite3.Connection, family: str) -> None:
        with transaction(conn):
            conn.execute(
                "UPDATE oauth_tokens SET revoked_at = ? WHERE family = ? AND revoked_at IS NULL",
                (timeutil.now_store(), family),
            )

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        with self._conn() as conn:
            row = self._token_row(conn, refresh_token, "refresh")
            if row is None or row["client_id"] != client.client_id:
                return None
            if row["revoked_at"] is not None:
                # A rotated-out refresh token came back: assume it leaked and end the grant.
                log.warning("revoked refresh token reused; revoking its grant")
                self._revoke_family(conn, row["family"])
                return None
        if row["expires_at"] < timeutil.now_epoch():
            return None
        return RefreshToken(
            token=refresh_token,
            client_id=row["client_id"],
            scopes=row["scopes"].split(),
            expires_at=row["expires_at"],
            resource=row["resource"],
            subject=row["subject"],
        )

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]
    ) -> OAuthToken:
        with self._conn() as conn:
            row = self._token_row(conn, refresh_token.token, "refresh")
            if row is None:
                raise TokenError("invalid_grant", "refresh token not found")
            with transaction(conn):
                rotated = conn.execute(
                    "UPDATE oauth_tokens SET revoked_at = ? WHERE token_hash = ?"
                    " AND revoked_at IS NULL",
                    (timeutil.now_store(), row["token_hash"]),
                ).rowcount
            if rotated != 1:
                raise TokenError("invalid_grant", "refresh token already used")
            assert refresh_token.subject is not None
            return self._issue(
                conn,
                family=row["family"],
                client_id=refresh_token.client_id,
                resource=refresh_token.resource,
                subject=refresh_token.subject,
            )

    async def load_access_token(self, token: str) -> AccessToken | None:
        with self._conn() as conn:
            row = self._token_row(conn, token, "access")
        if (
            row is None
            or row["revoked_at"] is not None
            or row["expires_at"] < timeutil.now_epoch()
            or (row["resource"] is not None and row["resource"].rstrip("/") != self.resource_url)
        ):
            return None
        return AccessToken(
            token=token,
            client_id=row["client_id"],
            scopes=row["scopes"].split(),
            expires_at=row["expires_at"],
            resource=row["resource"],
            subject=row["subject"],
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT family FROM oauth_tokens WHERE token_hash = ?", (hash_secret(token.token),)
            ).fetchone()
            if row is not None:
                self._revoke_family(conn, row["family"])
