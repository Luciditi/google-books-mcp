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
from google_books_mcp.server import (
    ALLOW_CLEAR_SHELF_ENV,
    ALLOW_DELETE_UPLOADED_ENV,
    create_server,
    is_clear_shelf_enabled,
    is_delete_uploaded_enabled,
)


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
        if request.url.path == "/books/v1/mylibrary/bookshelves/7/volumes":
            return httpx.Response(
                200,
                json={
                    "totalItems": 1,
                    "items": [
                        {
                            "id": "v1",
                            "volumeInfo": {"title": "Homo Deus"},
                            "userInfo": {"isPurchased": True, "acquiredTime": "2026-02-23T00:00:00Z"},
                        }
                    ],
                },
            )
        if request.url.path == "/books/v1/myconfig/getUserSettings":
            return httpx.Response(
                200,
                json={"notesExport": {"isEnabled": True, "folderName": "Play Books Notes"}},
            )
        if request.url.path == "/books/v1/series/get":
            return httpx.Response(
                200,
                json={"series": [{"seriesId": "s1", "title": "Dune Saga"}]},
            )
        if request.url.path == "/books/v1/users/42/bookshelves":
            return httpx.Response(
                200,
                json={"items": [{"id": 0, "title": "Favorites", "volumeCount": 1}]},
            )
        if request.url.path == "/books/v1/mylibrary/annotations":
            return httpx.Response(200, json={"totalItems": 0, "items": []})
        if request.url.path.endswith("/clearVolumes") or request.url.path.endswith("/deleteBook"):
            return httpx.Response(204)
        return httpx.Response(200, json={})

    return GoogleBooksClient(
        token_provider=lambda: "mock-token",
        transport=httpx.MockTransport(handler),
    )


async def test_default_tools_exclude_destructive_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(ALLOW_CLEAR_SHELF_ENV, raising=False)
    monkeypatch.delenv(ALLOW_DELETE_UPLOADED_ENV, raising=False)
    assert is_clear_shelf_enabled() is False
    assert is_delete_uploaded_enabled() is False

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
        "list_uploaded_books",
        "update_uploaded_book",
        "get_associated_volumes",
        "search_my_library",
        "get_user_settings",
        "get_family_info",
        "share_with_family",
        "unshare_with_family",
        "get_series",
        "get_series_membership",
        "list_user_bookshelves",
        "get_user_bookshelf",
        "list_user_shelf_volumes",
        "add_uploaded_book",
        "update_user_settings",
        "list_annotations",
        "create_annotation",
        "update_annotation",
        "delete_annotation",
    }
    assert names == expected_base
    assert len(names) == 31
    assert "clear_shelf_volumes" not in names
    assert "delete_uploaded_book" not in names


async def test_env_var_false_excludes_clear_shelf_volumes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ALLOW_CLEAR_SHELF_ENV, "false")
    monkeypatch.setenv(ALLOW_DELETE_UPLOADED_ENV, "false")
    assert is_clear_shelf_enabled() is False
    assert is_delete_uploaded_enabled() is False

    server = create_server(client=_mock_client())
    names = {t.name for t in await server.list_tools()}
    assert "clear_shelf_volumes" not in names
    assert "delete_uploaded_book" not in names


async def test_env_var_true_exposes_and_runs_clear_shelf_volumes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ALLOW_CLEAR_SHELF_ENV, "true")
    monkeypatch.delenv(ALLOW_DELETE_UPLOADED_ENV, raising=False)
    assert is_clear_shelf_enabled() is True

    server = create_server(client=_mock_client())
    names = {t.name for t in await server.list_tools()}
    assert "clear_shelf_volumes" in names
    assert len(names) == 32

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


async def test_delete_uploaded_book_env_gate_and_runtime_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(ALLOW_CLEAR_SHELF_ENV, raising=False)
    monkeypatch.setenv(ALLOW_DELETE_UPLOADED_ENV, "true")
    assert is_delete_uploaded_enabled() is True

    server = create_server(client=_mock_client())
    names = {t.name for t in await server.list_tools()}
    assert "delete_uploaded_book" in names
    assert len(names) == 32

    result = await server.call_tool("delete_uploaded_book", {"volume_id": "up1"})
    assert _extract_payload(result) == {"status": "deleted", "volumeId": "up1"}

    monkeypatch.setenv(ALLOW_DELETE_UPLOADED_ENV, "false")
    with pytest.raises(ToolError, match="delete_uploaded_book is disabled"):
        await server.call_tool("delete_uploaded_book", {"volume_id": "up1"})


async def test_call_search_my_library_and_user_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(ALLOW_CLEAR_SHELF_ENV, raising=False)
    monkeypatch.delenv(ALLOW_DELETE_UPLOADED_ENV, raising=False)
    server = create_server(client=_mock_client())

    lib = _extract_payload(await server.call_tool("search_my_library", {"query": "homo"}))
    assert lib["matchCount"] == 1
    assert lib["volumes"][0]["id"] == "v1"

    settings = _extract_payload(await server.call_tool("get_user_settings", {}))
    assert settings["notesExport"]["isEnabled"] is True

    series = _extract_payload(await server.call_tool("get_series", {"series_ids": ["s1"]}))
    assert series["series"][0]["title"] == "Dune Saga"

    user_shelves = _extract_payload(
        await server.call_tool("list_user_bookshelves", {"user_id": "42"})
    )
    assert user_shelves["totalShelves"] == 1

    ann = _extract_payload(await server.call_tool("list_annotations", {}))
    assert ann["returnedCount"] == 0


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
