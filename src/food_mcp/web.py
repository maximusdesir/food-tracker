"""HTTP entry point (Fly): MCP over streamable HTTP behind OAuth, the dashboard behind a Google
sign-in cookie, and the menu import route.

Thin layer: routing, cookies, CORS, and body checks here. OAuth decisions live in auth, menu
parsing in menu_import, storage in repo.
"""

from __future__ import annotations

import hmac
import json
import os
import re
from contextlib import closing
from typing import Any, cast

import uvicorn
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from starlette.requests import Request
from starlette.responses import (
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from food_mcp import auth, dashboard, db, menu_import, timeutil
from food_mcp.config import Settings, load_settings
from food_mcp.server import create_server

MIN_SECRET_LEN = 32
MAX_IMPORT_BYTES = 8 * 1024 * 1024
ALLOWED_ORIGIN = "https://dineoncampus.com"
SESSION_COOKIE = "__Host-food_session"
# On every response.
BASE_HEADERS = {
    "Strict-Transport-Security": "max-age=31536000",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}
# On HTML pages.
PAGE_HEADERS = {
    "Cache-Control": "no-store",
    "X-Robots-Tag": "noindex",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
        "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    ),
}
_LOCATION = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


def _require_secret(value: str | None, var: str) -> str:
    if value is None or len(value) < MIN_SECRET_LEN:
        raise ValueError(f"{var} must be set to at least {MIN_SECRET_LEN} characters")
    return value


def _require(value: str | None, var: str) -> str:
    if not value:
        raise ValueError(f"{var} must be set")
    return value


class SecurityHeaders:
    """Adds BASE_HEADERS to every HTTP response that doesn't already set them."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers: list[tuple[bytes, bytes]] = list(message.get("headers", []))
                present = {k.lower() for k, _ in headers}
                for k, v in BASE_HEADERS.items():
                    if k.lower().encode() not in present:
                        headers.append((k.lower().encode(), v.encode()))
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_headers)


def _page(title: str, message: str, status: int = 200) -> HTMLResponse:
    """A minimal page in the dashboard's style, for sign-in outcomes."""
    body = dashboard.MESSAGE_PAGE.format(title=title, message=message)
    return HTMLResponse(body, status_code=status, headers=PAGE_HEADERS)


def _cors_headers(request: Request) -> dict[str, str]:
    if request.headers.get("origin") != ALLOWED_ORIGIN:
        return {}
    return {"Access-Control-Allow-Origin": ALLOWED_ORIGIN, "Vary": "Origin"}


def _error(request: Request, status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status, headers=_cors_headers(request))


async def _read_capped(request: Request) -> bytes | None:
    """Body bytes, or None if it exceeds MAX_IMPORT_BYTES."""
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_IMPORT_BYTES:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def create_app(settings: Settings, google: auth.GoogleClient | None = None) -> ASGIApp:
    """The Fly app. Tests pass a fake GoogleClient; production builds one from settings."""
    public_url = _require(settings.public_url, "FOOD_PUBLIC_URL")
    allowed_email = _require(settings.allowed_email, "FOOD_ALLOWED_EMAIL")
    token = _require_secret(settings.import_token, "FOOD_IMPORT_TOKEN")
    if google is None:
        google = auth.GoogleClient(
            client_id=_require(settings.google_client_id, "GOOGLE_CLIENT_ID"),
            client_secret=_require(settings.google_client_secret, "GOOGLE_CLIENT_SECRET"),
            redirect_uri=f"{public_url}/auth/google/callback",
        )
    resource_url = f"{public_url}/mcp"
    provider = auth.FoodOAuthProvider(settings.db_path, resource_url, google, allowed_email)
    mcp = create_server(
        settings,
        auth=AuthSettings(
            issuer_url=public_url,  # pyright: ignore[reportArgumentType]
            resource_server_url=resource_url,  # pyright: ignore[reportArgumentType]
            required_scopes=[auth.SCOPE],
            client_registration_options=ClientRegistrationOptions(
                enabled=True, valid_scopes=[auth.SCOPE], default_scopes=[auth.SCOPE]
            ),
            revocation_options=RevocationOptions(enabled=True),
            # load_access_token checks the resource itself and also accepts tokens issued
            # without one, since not every client sends a resource indicator.
            validate_token_resource=False,
        ),
        auth_provider=provider,
    )

    @mcp.custom_route("/health", methods=["GET"])
    async def health(request: Request) -> Response:  # pyright: ignore[reportUnusedFunction]
        return JSONResponse({"status": "ok"})

    @mcp.custom_route("/menu-import", methods=["POST", "OPTIONS"])
    async def menu_import_route(request: Request) -> Response:  # pyright: ignore[reportUnusedFunction]
        """Raw Dine On Campus menu JSON for one meal period, posted from the user's browser."""
        cors = _cors_headers(request)
        if request.method == "OPTIONS":
            if not cors:
                return Response(status_code=403)
            return Response(
                status_code=204,
                headers={
                    **cors,
                    "Access-Control-Allow-Methods": "POST, OPTIONS",
                    "Access-Control-Allow-Headers": "Authorization, Content-Type",
                    "Access-Control-Max-Age": "600",
                },
            )

        auth = request.headers.get("authorization", "")
        scheme, _, given = auth.partition(" ")
        if scheme.lower() != "bearer" or not hmac.compare_digest(given.encode(), token.encode()):
            return _error(request, 401, "missing or invalid bearer token")

        location = request.query_params.get("location", "")
        if not _LOCATION.match(location):
            return _error(request, 400, "location must be a slug like main-hall")

        body = await _read_capped(request)
        if body is None:
            return _error(request, 413, f"body larger than {MAX_IMPORT_BYTES} bytes")
        try:
            payload: Any = json.loads(body)
        except ValueError:
            return _error(request, 400, "body is not valid JSON")
        if not isinstance(payload, dict):
            return _error(request, 400, "body must be a JSON object (the raw menu response)")

        try:
            with closing(db.connect(settings.db_path)) as conn:
                result = menu_import.import_dineoncampus(
                    conn, location, cast(dict[str, Any], payload)
                )
        except ValueError as e:
            return _error(request, 400, str(e))
        except (AttributeError, TypeError):
            return _error(request, 400, "menu response has an unexpected shape")
        return JSONResponse(result, headers=cors)

    @mcp.custom_route("/auth/google/callback", methods=["GET"])
    async def google_callback(request: Request) -> Response:  # pyright: ignore[reportUnusedFunction]
        """Google sends the browser here after sign-in, for both Claude and the dashboard."""
        state = request.query_params.get("state", "")
        code = request.query_params.get("code", "")
        if not state or not code:
            return _page("Sign-in stopped", "Google sign-in was cancelled. Start again.", 400)
        try:
            result = await provider.complete_login(state, code)
        except auth.LoginError as e:
            return _page("Sign-in stopped", str(e), 403)
        response = RedirectResponse(result.redirect_url, status_code=302)
        if result.session_token is not None:
            response.set_cookie(
                SESSION_COOKIE,
                result.session_token,
                max_age=auth.SESSION_TTL,
                path="/",
                secure=True,
                httponly=True,
                samesite="lax",
            )
        return response

    @mcp.custom_route("/dash", methods=["GET"])
    async def dash(request: Request) -> Response:  # pyright: ignore[reportUnusedFunction]
        """Read-only dashboard for whoever holds a valid session cookie."""
        cookie = request.cookies.get(SESSION_COOKIE)
        with closing(db.connect(settings.db_path)) as conn:
            signed_in = cookie is not None and auth.get_session(conn, cookie) is not None
        if not signed_in:
            try:
                return RedirectResponse(provider.start_dashboard_login(), status_code=302)
            except auth.TooManyPending as e:
                return _page("Try again soon", str(e), 429)
        try:
            day = timeutil.parse_local_date(request.query_params.get("date"), settings.tz)
        except ValueError as e:
            return PlainTextResponse(str(e), status_code=400)
        with closing(db.connect(settings.db_path)) as conn:
            page = dashboard.render(conn, settings.tz, day, "/dash")
        return HTMLResponse(page, headers=PAGE_HEADERS)

    @mcp.custom_route("/logout", methods=["POST"])
    async def logout(request: Request) -> Response:  # pyright: ignore[reportUnusedFunction]
        cookie = request.cookies.get(SESSION_COOKIE)
        if cookie:
            with closing(db.connect(settings.db_path)) as conn:
                auth.delete_session(conn, cookie)
        response = _page("Signed out", "You're signed out of the dashboard.")
        response.delete_cookie(SESSION_COOKIE, path="/", secure=True, httponly=True, samesite="lax")
        return response

    # Stateless + JSON responses: no server-side sessions to lose when Fly stops the machine.
    app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        host="0.0.0.0",
    )
    return SecurityHeaders(app)


def _drop_privileges(data_dir: str, uid: int) -> None:
    """In the container we start as root only to hand the Fly volume (mounted root-owned) to
    the app user, then switch to that user for good before serving anything."""
    for root, dirs, files in os.walk(data_dir):
        for name in [root, *(os.path.join(root, n) for n in dirs + files)]:
            os.chown(name, uid, uid)
    os.setgroups([])
    os.setgid(uid)
    os.setuid(uid)


def main() -> None:
    settings = load_settings()
    run_as = os.environ.get("FOOD_RUN_AS_UID")
    if run_as and os.geteuid() == 0:
        _drop_privileges(os.path.dirname(os.path.abspath(settings.db_path)), int(run_as))
    # access_log=False: OAuth callback URLs carry one-time codes; keep them out of logs.
    uvicorn.run(
        create_app(settings),
        host="0.0.0.0",
        port=settings.port,
        access_log=False,
        proxy_headers=True,
        forwarded_allow_ips="*",
    )


if __name__ == "__main__":
    main()
