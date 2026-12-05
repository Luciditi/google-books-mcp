"""OAuth 2.0 credential loading, interactive Desktop flow, and token refresh."""

from __future__ import annotations

import html
import os
import tempfile
import threading
import time
import webbrowser
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow, InstalledAppFlow

BOOKS_SCOPES = ["https://www.googleapis.com/auth/books"]
DEFAULT_CREDENTIALS_DIR = "~/.config/google-books-mcp"
TOKEN_FILENAME = "token.json"

CLIENT_ID_ENV = "GOOGLE_OAUTH_CLIENT_ID"
CLIENT_SECRET_ENV = "GOOGLE_OAUTH_CLIENT_SECRET"
CREDENTIALS_DIR_ENV = "GOOGLE_BOOKS_CREDENTIALS_DIR"

AUTH_COMMAND_HINT = "google-books-mcp auth"


class AuthConfigError(RuntimeError):
    """Raised when required OAuth client environment variables are missing."""


class AuthRequiredError(RuntimeError):
    """Raised when no valid or refreshable OAuth token is available."""


def get_credentials_dir() -> Path:
    """Return the resolved credentials directory path.

    Resolution order:
      1. GOOGLE_BOOKS_CREDENTIALS_DIR (if set and non-empty)
      2. $XDG_CONFIG_HOME/google-books-mcp (if XDG_CONFIG_HOME is set)
      3. ~/.config/google-books-mcp
    """
    raw = os.environ.get(CREDENTIALS_DIR_ENV, "").strip()
    if raw:
        return Path(os.path.expandvars(os.path.expanduser(raw)))
    xdg_config = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if xdg_config:
        return Path(os.path.expandvars(os.path.expanduser(xdg_config))) / "google-books-mcp"
    return Path(os.path.expandvars(os.path.expanduser(DEFAULT_CREDENTIALS_DIR)))


def get_token_path(token_path: Path | None = None) -> Path:
    """Return the resolved path to token.json."""
    if token_path is not None:
        return Path(os.path.expandvars(os.path.expanduser(str(token_path))))
    return get_credentials_dir() / TOKEN_FILENAME


def build_client_config() -> dict[str, Any]:
    """Build a Google OAuth 'installed' client config dict from environment variables."""
    client_id = os.environ.get(CLIENT_ID_ENV, "").strip()
    client_secret = os.environ.get(CLIENT_SECRET_ENV, "").strip()

    missing = []
    if not client_id:
        missing.append(CLIENT_ID_ENV)
    if not client_secret:
        missing.append(CLIENT_SECRET_ENV)
    if missing:
        raise AuthConfigError(
            f"Missing required OAuth environment variable(s): {', '.join(missing)}"
        )

    return {
        "installed": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
            "redirect_uris": ["http://localhost"],
        }
    }


def save_credentials(creds: Credentials, token_path: Path | None = None) -> Path:
    """Atomically persist OAuth credentials JSON with 0600 permissions."""
    target = get_token_path(token_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(target.parent, 0o700)

    payload = creds.to_json()
    fd, tmp_name = tempfile.mkstemp(
        prefix=".token.", suffix=".tmp", dir=str(target.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        os.chmod(tmp_path, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.replace(tmp_path, target)
        os.chmod(target, 0o600)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    return target


def load_credentials(token_path: Path | None = None) -> Credentials | None:
    """Load OAuth credentials from token.json if present."""
    target = get_token_path(token_path)
    if not target.exists():
        return None
    return Credentials.from_authorized_user_file(str(target), BOOKS_SCOPES)


def get_valid_credentials(
    token_path: Path | None = None,
    request_factory: Callable[[], Any] | None = None,
) -> Credentials:
    """Return valid credentials, refreshing and persisting them if expired."""
    target = get_token_path(token_path)
    creds = load_credentials(target)
    if creds is None:
        raise AuthRequiredError(
            f"No Google Books OAuth token found at {target}. "
            "Call the `auth_start` MCP tool to sign in via your browser, "
            f"or run in a terminal:\n  {AUTH_COMMAND_HINT}"
        )

    if creds.valid:
        return creds

    if creds.expired and creds.refresh_token:
        req = (request_factory or Request)()
        try:
            creds.refresh(req)
        except RefreshError as exc:
            raise AuthRequiredError(
                f"Google Books OAuth token refresh failed ({exc}). "
                "Call the `auth_start` MCP tool to re-authorize via your browser, "
                f"or run in a terminal:\n  {AUTH_COMMAND_HINT}"
            ) from exc
        save_credentials(creds, target)
        return creds

    raise AuthRequiredError(
        f"Stored Google Books OAuth token at {target} is expired and cannot be refreshed. "
        "Call the `auth_start` MCP tool to re-authorize via your browser, "
        f"or run in a terminal:\n  {AUTH_COMMAND_HINT}"
    )


def get_access_token(
    token_path: Path | None = None,
    request_factory: Callable[[], Any] | None = None,
) -> str:
    """Return a valid OAuth bearer access token string."""
    creds = get_valid_credentials(token_path=token_path, request_factory=request_factory)
    if not creds.token:
        raise AuthRequiredError("Loaded OAuth credentials did not contain an access token.")
    return creds.token


def run_interactive_auth(token_path: Path | None = None, port: int = 0) -> Path:
    """Run the local browser Desktop OAuth flow and persist token.json."""
    client_config = build_client_config()
    flow = InstalledAppFlow.from_client_config(client_config, BOOKS_SCOPES)
    creds = flow.run_local_server(
        port=port,
        access_type="offline",
        prompt="consent",
    )
    return save_credentials(creds, token_path=token_path)


def get_auth_status(token_path: Path | None = None) -> dict[str, Any]:
    """Return non-sensitive auth configuration and token status."""
    target = get_token_path(token_path)
    client_id_set = bool(os.environ.get(CLIENT_ID_ENV, "").strip())
    client_secret_set = bool(os.environ.get(CLIENT_SECRET_ENV, "").strip())

    status: dict[str, Any] = {
        "client_id_configured": client_id_set,
        "client_secret_configured": client_secret_set,
        "token_path": str(target),
        "token_exists": target.exists(),
        "valid": False,
        "expired": None,
        "has_refresh_token": False,
        "expiry": None,
        "scopes": [],
    }

    creds = load_credentials(target)
    if creds is not None:
        status.update(
            {
                "valid": bool(creds.valid),
                "expired": bool(creds.expired),
                "has_refresh_token": bool(creds.refresh_token),
                "expiry": creds.expiry.isoformat() if creds.expiry else None,
                "scopes": list(creds.scopes or []),
            }
        )

    return status


class BackgroundOAuthManager:
    """Manages a short-lived local loopback OAuth callback server for in-MCP sign-in."""

    def __init__(
        self,
        *,
        flow_factory: Callable[[dict[str, Any], list[str]], Flow] | None = None,
        browser_opener: Callable[[str], bool] | None = None,
    ) -> None:
        self._flow_factory = flow_factory or (
            lambda cfg, scopes: Flow.from_client_config(cfg, scopes=scopes)
        )
        self._browser_opener = browser_opener or (
            lambda url: webbrowser.open(url, new=1, autoraise=True)
        )
        self._lock = threading.Lock()
        self._state: str = "idle"
        self._error: str | None = None
        self._cancel_event: threading.Event | None = None
        self._thread: threading.Thread | None = None
        self._server: HTTPServer | None = None

    def status(self) -> dict[str, Any]:
        """Return current background OAuth flow status without sensitive values."""
        with self._lock:
            result: dict[str, Any] = {"state": self._state}
            if self._error:
                result["error"] = self._error
            return result

    def cancel(self) -> None:
        """Stop any currently waiting background OAuth listener."""
        with self._lock:
            cancel_event = self._cancel_event
            thread = self._thread
        if cancel_event is not None:
            cancel_event.set()
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)

    def start(
        self,
        *,
        token_path: Path | None = None,
        open_browser: bool = True,
        port: int = 0,
        timeout_seconds: int = 300,
    ) -> dict[str, Any]:
        """Start a loopback callback listener and return the Google OAuth consent URL."""
        if timeout_seconds < 10 or timeout_seconds > 900:
            raise ValueError("timeout_seconds must be between 10 and 900.")

        client_config = build_client_config()
        target = get_token_path(token_path)

        self.cancel()

        cancel_event = threading.Event()
        completed_event = threading.Event()
        manager = self

        flow = self._flow_factory(client_config, BOOKS_SCOPES)
        expected_state_holder: dict[str, str] = {}

        class CallbackHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                # Never write HTTP access logs to stdout/stderr during MCP stdio operation.
                return

            def _send_html(self, status_code: int, title: str, body: str) -> None:
                doc = (
                    "<!doctype html><html><head><meta charset='utf-8'>"
                    f"<title>{html.escape(title)}</title></head>"
                    "<body style='font-family:system-ui,sans-serif;max-width:520px;margin:48px auto;line-height:1.5'>"
                    f"<h2>{html.escape(title)}</h2><p>{html.escape(body)}</p>"
                    "</body></html>"
                ).encode("utf-8")
                self.send_response(status_code)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(doc)))
                self.end_headers()
                self.wfile.write(doc)

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                if parsed.path != "/":
                    self.send_response(404)
                    self.end_headers()
                    return

                params = parse_qs(parsed.query)
                oauth_error = (params.get("error") or [None])[0]
                if oauth_error:
                    desc = (params.get("error_description") or [oauth_error])[0]
                    with manager._lock:
                        manager._state = "error"
                        manager._error = f"Google OAuth returned error: {desc}"
                    self._send_html(
                        400,
                        "Authorization Failed",
                        f"Google returned an error: {desc}. You can close this tab.",
                    )
                    completed_event.set()
                    return

                received_state = (params.get("state") or [None])[0]
                code = (params.get("code") or [None])[0]
                if not received_state or received_state != expected_state_holder.get("state"):
                    self._send_html(
                        400,
                        "Invalid OAuth State",
                        "State mismatch detected. Please restart authorization from your MCP client.",
                    )
                    return

                if not code:
                    self._send_html(
                        400,
                        "Missing Authorization Code",
                        "No authorization code was received. Please try again.",
                    )
                    return

                try:
                    flow.fetch_token(code=code)
                    save_credentials(flow.credentials, token_path=target)
                except Exception as exc:
                    with manager._lock:
                        manager._state = "error"
                        manager._error = f"Failed to exchange OAuth code: {exc}"
                    self._send_html(
                        500,
                        "Token Exchange Failed",
                        f"Could not complete Google Books sign-in: {exc}",
                    )
                    completed_event.set()
                    return

                with manager._lock:
                    manager._state = "completed"
                    manager._error = None
                self._send_html(
                    200,
                    "Google Books Connected",
                    "Authorization succeeded and your token has been saved. "
                    "You can close this tab and return to your MCP client.",
                )
                completed_event.set()

        server = HTTPServer(("127.0.0.1", port), CallbackHandler)
        server.timeout = 0.5
        actual_port = server.server_address[1]
        redirect_uri = f"http://127.0.0.1:{actual_port}/"
        flow.redirect_uri = redirect_uri

        auth_url, state = flow.authorization_url(
            access_type="offline",
            prompt="consent",
        )
        expected_state_holder["state"] = state

        def _serve_until_done() -> None:
            deadline = time.monotonic() + timeout_seconds
            try:
                while not cancel_event.is_set() and not completed_event.is_set():
                    if time.monotonic() >= deadline:
                        with manager._lock:
                            if manager._state == "awaiting_browser":
                                manager._state = "timed_out"
                                manager._error = (
                                    f"OAuth sign-in timed out after {timeout_seconds}s."
                                )
                        break
                    server.handle_request()
            finally:
                server.server_close()

        thread = threading.Thread(
            target=_serve_until_done,
            name="google-books-oauth-callback",
            daemon=True,
        )

        with self._lock:
            self._state = "awaiting_browser"
            self._error = None
            self._cancel_event = cancel_event
            self._server = server
            self._thread = thread

        thread.start()

        browser_opened = False
        if open_browser:
            try:
                browser_opened = bool(self._browser_opener(auth_url))
            except Exception:
                browser_opened = False

        return {
            "status": "awaiting_browser",
            "authUrl": auth_url,
            "redirectUri": redirect_uri,
            "browserOpened": browser_opened,
            "expiresInSeconds": timeout_seconds,
            "instructions": (
                "Complete Google sign-in in your browser (open authUrl if it did not launch automatically). "
                "Your token will be saved automatically once you approve; then call auth_status or any Books tool."
            ),
        }
