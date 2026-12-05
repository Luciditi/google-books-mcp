"""Unit tests for MCPServer tool registration, env gating, and tool invocation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from google_books_mcp import auth
from google_books_mcp.auth import BackgroundOAuthManager
from google_books_mcp.client import GoogleBooksClient
from google_books_mcp.server import ALLOW_CLEAR_SHELF_ENV, create_server, is_clear_shelf_enabled


def _extract_payload(result: Any) -> dict[str, Any]:
    if getattr(result, "structured_content", None) is not None:
        return result.structured_content
    return json.loads(result.content[0].text)


def _mock_client() -> GoogleBooksClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/books/v1/mylibrary/bookshelves":
            return httpx.Response(
                200,
                json={"items": [{"id": 3, "title": "Reading now", "volumeCount": 1}]},
            )
        if request.url.path.endswith("/clearVolumes"):
            return httpx.Response(204)
        return httpx.Response(200, json={})

    return GoogleBooksClient(
        token_provider=lambda: "mock-token",
        transport=httpx.MockTransport(handler),
    )


async def test_default_tools_exclude_clear_shelf_volumes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(ALLOW_CLEAR_SHELF_ENV, raising=False)
    assert is_clear_shelf_enabled() is False

    server = create_server(client=_mock_client())
    tools = await server.list_tools()
    names = {t.name for t in tools}

    expected_base = {
        "auth_status",
        "auth_start",
        "list_bookshelves",
        "get_bookshelf",
        "list_shelf_volumes",
        "get_volume",
        "search_books",
        "get_reading_position",
        "set_reading_position",
        "add_volume_to_shelf",
        "remove_volume_from_shelf",
        "move_volume_in_shelf",
    }
    assert names == expected_base
    assert "clear_shelf_volumes" not in names


async def test_env_var_false_excludes_clear_shelf_volumes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ALLOW_CLEAR_SHELF_ENV, "false")
    assert is_clear_shelf_enabled() is False

    server = create_server(client=_mock_client())
    names = {t.name for t in await server.list_tools()}
    assert "clear_shelf_volumes" not in names


async def test_env_var_true_exposes_and_runs_clear_shelf_volumes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ALLOW_CLEAR_SHELF_ENV, "true")
    assert is_clear_shelf_enabled() is True

    server = create_server(client=_mock_client())
    names = {t.name for t in await server.list_tools()}
    assert "clear_shelf_volumes" in names
    assert len(names) == 13

    result = await server.call_tool("clear_shelf_volumes", {"shelf_id": "1001"})
    payload = _extract_payload(result)
    assert payload == {"status": "cleared", "shelfId": "1001"}


async def test_runtime_guard_blocks_clear_shelf_if_env_disabled_later(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ALLOW_CLEAR_SHELF_ENV, "true")
    server = create_server(client=_mock_client())

    monkeypatch.setenv(ALLOW_CLEAR_SHELF_ENV, "false")
    with pytest.raises(ToolError, match="clear_shelf_volumes is disabled"):
        await server.call_tool("clear_shelf_volumes", {"shelf_id": "1001"})


async def test_call_list_bookshelves_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ALLOW_CLEAR_SHELF_ENV, raising=False)
    server = create_server(client=_mock_client())

    result = await server.call_tool("list_bookshelves", {})
    payload = _extract_payload(result)
    assert payload["totalShelves"] == 1
    assert payload["shelves"][0]["id"] == "3"


async def test_auth_status_and_auth_start_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(auth.CREDENTIALS_DIR_ENV, str(tmp_path))
    monkeypatch.setenv(auth.CLIENT_ID_ENV, "cid-123")
    monkeypatch.setenv(auth.CLIENT_SECRET_ENV, "csec-456")

    class _DummyFlow:
        redirect_uri: str | None = None

        def authorization_url(self, **kwargs: Any) -> tuple[str, str]:
            return (f"https://accounts.google.com/o/oauth2/auth?redirect_uri={self.redirect_uri}", "s1")

    manager = BackgroundOAuthManager(
        flow_factory=lambda cfg, scopes: _DummyFlow(),
        browser_opener=lambda url: False,
    )
    server = create_server(client=_mock_client(), auth_manager=manager)

    try:
        status_res = _extract_payload(await server.call_tool("auth_status", {}))
        assert status_res["client_id_configured"] is True
        assert status_res["token_exists"] is False
        assert status_res["pendingAuth"] == {"state": "idle"}

        start_res = _extract_payload(
            await server.call_tool("auth_start", {"open_browser": False, "timeout_seconds": 30})
        )
        assert start_res["status"] == "awaiting_browser"
        assert start_res["browserOpened"] is False
        assert start_res["redirectUri"].startswith("http://127.0.0.1:")

        after_res = _extract_payload(await server.call_tool("auth_status", {}))
        assert after_res["pendingAuth"]["state"] == "awaiting_browser"
    finally:
        manager.cancel()
