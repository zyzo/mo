"""OAuth for remote MCP servers that take short-lived bearer tokens (Google's Gmail and Calendar).

A server entry in mcp.json may carry an `oauth` block with a client id, client secret and
refresh token. Access tokens are fetched from the token endpoint and refreshed before they
expire, or after a 401. `assistant google-login` obtains the refresh token once, on a machine
with a browser.
"""

from __future__ import annotations

import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Generator
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"

# Scopes Google lists for its Gmail and Calendar MCP servers.
GOOGLE_SCOPES = (
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/calendar.calendarlist.readonly",
    "https://www.googleapis.com/auth/calendar.events.freebusy",
    "https://www.googleapis.com/auth/calendar.events.readonly",
    "https://www.googleapis.com/auth/calendar.events",
)

LOGIN_PORT = 8765
_MARGIN = 60  # refresh this many seconds before the token expires


class OAuthError(Exception):
    pass


class RefreshTokenAuth(httpx.Auth):
    """httpx auth that keeps a fresh access token from a refresh token. Works for sync and async clients."""

    requires_response_body = True

    def __init__(self, client_id: str, client_secret: str, refresh_token: str, token_url: str = GOOGLE_TOKEN_URL):
        self.client_id = client_id
        self.client_secret = client_secret
        self.refresh_token = refresh_token
        self.token_url = token_url
        self._token: str | None = None
        self._expires_at = 0.0

    def _refresh_request(self) -> httpx.Request:
        return httpx.Request(
            "POST",
            self.token_url,
            data={
                "grant_type": "refresh_token",
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "refresh_token": self.refresh_token,
            },
        )

    def _store(self, response: httpx.Response) -> None:
        if response.status_code != 200:
            # The body names the reason (e.g. invalid_grant) and holds no secret.
            raise OAuthError(f"token refresh failed ({response.status_code}): {response.text[:200]}")
        body = response.json()
        self._token = body["access_token"]
        self._expires_at = time.monotonic() + int(body.get("expires_in", 3600)) - _MARGIN

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response, None]:
        if self._token is None or time.monotonic() >= self._expires_at:
            self._store((yield self._refresh_request()))
        request.headers["Authorization"] = f"Bearer {self._token}"
        response = yield request
        if response.status_code == 401:  # revoked or expired early: refresh once and retry
            self._store((yield self._refresh_request()))
            request.headers["Authorization"] = f"Bearer {self._token}"
            yield request


def auth_from_spec(name: str, spec: dict) -> RefreshTokenAuth:
    missing = [key for key in ("client_id", "client_secret", "refresh_token") if not spec.get(key)]
    if missing:
        raise OAuthError(f'MCP server "{name}": oauth needs {", ".join(missing)}')
    return RefreshTokenAuth(
        spec["client_id"], spec["client_secret"], spec["refresh_token"], spec.get("token_url") or GOOGLE_TOKEN_URL
    )


def google_login(client_id: str, client_secret: str, port: int = LOGIN_PORT) -> str:
    """Run the browser sign-in once and return a refresh token."""
    redirect_uri = f"http://localhost:{port}/"
    state = secrets.token_urlsafe(16)
    url = GOOGLE_AUTH_URL + "?" + urllib.parse.urlencode(
        {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(GOOGLE_SCOPES),
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
        }
    )
    result: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.path).query))
            if "code" not in query and "error" not in query:
                self.send_response(404)
                self.end_headers()
                return
            result.update(query)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Signed in. You can close this tab and return to the terminal.")

        def log_message(self, *args) -> None:
            pass

    server = HTTPServer(("localhost", port), Handler)
    print(f"Open this link in your browser and sign in with the Google account the assistant should use:\n\n{url}\n")
    try:
        while not result:
            server.handle_request()
    finally:
        server.server_close()
    if result.get("state") != state:
        raise OAuthError("sign-in answer did not match this request; run the command again")
    if "error" in result:
        raise OAuthError(f"sign-in was refused: {result['error']}")

    data = urllib.parse.urlencode(
        {
            "grant_type": "authorization_code",
            "code": result["code"],
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect_uri,
        }
    ).encode()
    try:
        with urllib.request.urlopen(GOOGLE_TOKEN_URL, data=data, timeout=30) as response:
            body = json.loads(response.read())
    except urllib.error.HTTPError as exc:
        raise OAuthError(f"code exchange failed ({exc.code}): {exc.read()[:200].decode(errors='replace')}") from exc
    if "refresh_token" not in body:
        raise OAuthError("Google returned no refresh token; remove the app at myaccount.google.com/connections and retry")
    granted = set(body.get("scope", "").split())
    missing = [s.rsplit("/", 1)[-1] for s in GOOGLE_SCOPES if s not in granted]
    if missing:
        print(f"Warning: these permissions were not granted, so some tools will fail: {', '.join(missing)}")
    return body["refresh_token"]
