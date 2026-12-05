"""Unit tests for OAuth token handling and credential persistence."""

from __future__ import annotations

import datetime as dt
import json
import stat
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
from google.auth.exceptions import RefreshError
from google.oauth2.credentials import Credentials

from google_books_mcp import auth


def _make_creds(*, expired: bool = False, refresh_token: str | None = "refresh-123") -> Credentials:
    delta = dt.timedelta(hours=-1) if expired else dt.timedelta(hours=1)
    expiry = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) + delta
    return Credentials(
        token="access-token-abc",
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id="client-id-123",
        client_secret="client-secret-456",
        scopes=auth.BOOKS_SCOPES,
        expiry=expiry,
    )


def test_build_client_config_missing_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(auth.CLIENT_ID_ENV, raising=False)
    monkeypatch.delenv(auth.CLIENT_SECRET_ENV, raising=False)

    with pytest.raises(auth.AuthConfigError, match=auth.CLIENT_ID_ENV):
        auth.build_client_config()


def test_build_client_config_success(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(auth.CLIENT_ID_ENV, "my-client-id")
    monkeypatch.setenv(auth.CLIENT_SECRET_ENV, "my-client-secret")

    cfg = auth.build_client_config()
    assert cfg["installed"]["client_id"] == "my-client-id"
    assert cfg["installed"]["client_secret"] == "my-client-secret"
    assert cfg["installed"]["redirect_uris"] == ["http://localhost"]


def test_get_credentials_dir_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(auth.CREDENTIALS_DIR_ENV, raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    assert auth.get_credentials_dir() == Path.home() / ".config" / "google-books-mcp"

    xdg_dir = tmp_path / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_dir))
    assert auth.get_credentials_dir() == xdg_dir / "google-books-mcp"

    explicit_dir = tmp_path / "custom-creds"
    monkeypatch.setenv(auth.CREDENTIALS_DIR_ENV, str(explicit_dir))
    assert auth.get_credentials_dir() == explicit_dir


def test_save_and_load_credentials_permissions(tmp_path: Path) -> None:
    token_path = tmp_path / "creds" / "token.json"
    creds = _make_creds(expired=False)

    saved = auth.save_credentials(creds, token_path=token_path)
    assert saved == token_path
    assert token_path.exists()

    file_mode = stat.S_IMODE(token_path.stat().st_mode)
    dir_mode = stat.S_IMODE(token_path.parent.stat().st_mode)
    assert file_mode == 0o600
    assert dir_mode == 0o700

    loaded = auth.load_credentials(token_path)
    assert loaded is not None
    assert loaded.token == "access-token-abc"
    assert loaded.refresh_token == "refresh-123"


def test_get_access_token_missing_file(tmp_path: Path) -> None:
    token_path = tmp_path / "missing.json"
    with pytest.raises(auth.AuthRequiredError, match="google-books-mcp auth"):
        auth.get_access_token(token_path=token_path)


def test_get_access_token_valid_cached(tmp_path: Path) -> None:
    token_path = tmp_path / "token.json"
    auth.save_credentials(_make_creds(expired=False), token_path=token_path)

    token = auth.get_access_token(token_path=token_path)
    assert token == "access-token-abc"


def test_get_access_token_refreshes_expired_and_persists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token_path = tmp_path / "token.json"
    auth.save_credentials(_make_creds(expired=True), token_path=token_path)

    def fake_refresh(self: Credentials, request: object) -> None:
        self.token = "refreshed-token-xyz"
        self.expiry = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) + dt.timedelta(hours=1)

    monkeypatch.setattr(Credentials, "refresh", fake_refresh)
    token = auth.get_access_token(token_path=token_path, request_factory=MagicMock)
    assert token == "refreshed-token-xyz"

    stored = json.loads(token_path.read_text(encoding="utf-8"))
    assert stored["token"] == "refreshed-token-xyz"


def test_get_access_token_refresh_failure_raises_auth_required(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token_path = tmp_path / "token.json"
    auth.save_credentials(_make_creds(expired=True), token_path=token_path)

    def failing_refresh(self: Credentials, request: object) -> None:
        raise RefreshError("Token has been expired or revoked.")

    monkeypatch.setattr(Credentials, "refresh", failing_refresh)
    with pytest.raises(auth.AuthRequiredError, match="refresh failed"):
        auth.get_access_token(token_path=token_path, request_factory=MagicMock)


def test_get_auth_status_hides_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token_path = tmp_path / "token.json"
    monkeypatch.setenv(auth.CLIENT_ID_ENV, "super-secret-client-id")
    monkeypatch.setenv(auth.CLIENT_SECRET_ENV, "super-secret-client-secret")
    auth.save_credentials(_make_creds(expired=False), token_path=token_path)

    status = auth.get_auth_status(token_path=token_path)
    serialized = json.dumps(status)
    assert status["client_id_configured"] is True
    assert status["client_secret_configured"] is True
    assert status["token_exists"] is True
    assert status["valid"] is True
    assert status["has_refresh_token"] is True
    assert "super-secret" not in serialized
    assert "access-token-abc" not in serialized
    assert "refresh-123" not in serialized


class _FakeFlow:
    def __init__(self, *, credentials: Credentials | None = None) -> None:
        self.redirect_uri: str | None = None
        self.credentials: Credentials = credentials or _make_creds(expired=False)
        self.fetched_codes: list[str] = []
        self.auth_url_kwargs: dict[str, Any] = {}

    def authorization_url(self, **kwargs: Any) -> tuple[str, str]:
        self.auth_url_kwargs = kwargs
        return (
            f"https://accounts.google.com/o/oauth2/auth?redirect_uri={self.redirect_uri}&state=test-state-123",
            "test-state-123",
        )

    def fetch_token(self, *, code: str) -> None:
        self.fetched_codes.append(code)


def test_background_oauth_completes_on_valid_callback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(auth.CLIENT_ID_ENV, "cid")
    monkeypatch.setenv(auth.CLIENT_SECRET_ENV, "csec")
    token_path = tmp_path / "oauth" / "token.json"

    fake_flow = _FakeFlow()
    opened_urls: list[str] = []
    manager = auth.BackgroundOAuthManager(
        flow_factory=lambda cfg, scopes: fake_flow,
        browser_opener=lambda url: opened_urls.append(url) or True,
    )

    try:
        started = manager.start(token_path=token_path, open_browser=True, timeout_seconds=30)
        assert "include_granted_scopes" not in fake_flow.auth_url_kwargs
        assert started["status"] == "awaiting_browser"
        assert started["browserOpened"] is True
        assert started["redirectUri"].startswith("http://127.0.0.1:")
        assert len(opened_urls) == 1
        assert manager.status()["state"] == "awaiting_browser"

        base = started["redirectUri"].rstrip("/")

        # Non-root requests (e.g. /favicon.ico) return 404 and keep listener alive.
        fav = httpx.get(f"{base}/favicon.ico", timeout=5.0)
        assert fav.status_code == 404
        assert manager.status()["state"] == "awaiting_browser"

        # Mismatched state returns 400 and keeps listener alive.
        bad_state = httpx.get(f"{base}/?state=wrong&code=abc", timeout=5.0)
        assert bad_state.status_code == 400
        assert manager.status()["state"] == "awaiting_browser"

        # Valid callback exchanges code, saves 0600 token.json, and marks completed.
        ok = httpx.get(f"{base}/?state=test-state-123&code=auth-code-999", timeout=5.0)
        assert ok.status_code == 200
        assert "Google Books Connected" in ok.text
        assert fake_flow.fetched_codes == ["auth-code-999"]
        assert manager.status() == {"state": "completed"}
        assert token_path.exists()
        assert stat.S_IMODE(token_path.stat().st_mode) == 0o600
    finally:
        manager.cancel()


def test_background_oauth_records_oauth_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(auth.CLIENT_ID_ENV, "cid")
    monkeypatch.setenv(auth.CLIENT_SECRET_ENV, "csec")
    token_path = tmp_path / "token.json"

    manager = auth.BackgroundOAuthManager(
        flow_factory=lambda cfg, scopes: _FakeFlow(),
        browser_opener=lambda url: False,
    )

    try:
        started = manager.start(token_path=token_path, open_browser=False, timeout_seconds=30)
        base = started["redirectUri"].rstrip("/")
        resp = httpx.get(f"{base}/?error=access_denied", timeout=5.0)
        assert resp.status_code == 400
        status = manager.status()
        assert status["state"] == "error"
        assert "access_denied" in status["error"]
        assert not token_path.exists()
    finally:
        manager.cancel()
