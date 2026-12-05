"""Unit tests for GoogleBooksClient using httpx.MockTransport."""

from __future__ import annotations

import httpx
import pytest

from google_books_mcp.client import GoogleBooksAPIError, GoogleBooksClient


def _make_client(handler) -> GoogleBooksClient:
    return GoogleBooksClient(
        token_provider=lambda: "test-bearer-token",
        transport=httpx.MockTransport(handler),
    )


async def test_list_bookshelves() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/books/v1/mylibrary/bookshelves"
        assert request.headers["Authorization"] == "Bearer test-bearer-token"
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "id": 3,
                        "title": "Reading now",
                        "access": "PRIVATE",
                        "volumeCount": 2,
                        "updated": "2026-12-01T10:00:00.000Z",
                    }
                ]
            },
        )

    client = _make_client(handler)
    result = await client.list_bookshelves()
    assert result["totalShelves"] == 1
    assert result["shelves"][0]["id"] == "3"
    assert result["shelves"][0]["title"] == "Reading now"
    assert result["shelves"][0]["volumeCount"] == 2


async def test_get_bookshelf() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/books/v1/mylibrary/bookshelves/1001"
        return httpx.Response(
            200,
            json={
                "id": 1001,
                "title": "Sci-Fi",
                "access": "PRIVATE",
                "volumeCount": 5,
                "description": "Favorites",
            },
        )

    client = _make_client(handler)
    shelf = await client.get_bookshelf("1001")
    assert shelf["id"] == "1001"
    assert shelf["description"] == "Favorites"


async def test_list_shelf_volumes_clamps_max_results_and_extracts_user_info() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/books/v1/mylibrary/bookshelves/3/volumes"
        assert request.url.params["maxResults"] == "40"
        assert request.url.params["startIndex"] == "0"
        return httpx.Response(
            200,
            json={
                "totalItems": 2,
                "items": [
                    {
                        "id": "vol123",
                        "volumeInfo": {
                            "title": "Dune",
                            "authors": ["Frank Herbert"],
                            "pageCount": 688,
                            "contentVersion": "1.2.3.0.preview.3",
                            "industryIdentifiers": [
                                {"type": "ISBN_13", "identifier": "9780441172719"},
                                {"type": "ISBN_10", "identifier": "0441172717"},
                            ],
                        },
                        "userInfo": {
                            "isPurchased": True,
                            "updated": "2026-12-04T20:15:00.000Z",
                            "readingPosition": {
                                "volumeId": "vol123",
                                "epubCfiPosition": "epubcfi(/6/14!/4/2/1:0)",
                                "updated": "2026-12-04T20:15:00.000Z",
                            },
                        },
                    }
                ],
            },
        )

    client = _make_client(handler)
    result = await client.list_shelf_volumes("3", max_results=999, start_index=0)
    assert result["totalItems"] == 2
    assert result["returnedCount"] == 1
    assert result["hasMore"] is True
    vol = result["volumes"][0]
    assert vol["id"] == "vol123"
    assert vol["isbn13"] == "9780441172719"
    assert vol["isbn10"] == "0441172717"
    assert vol["userInfo"]["isPurchased"] is True
    assert vol["userInfo"]["readingPosition"]["epubCfiPosition"] == "epubcfi(/6/14!/4/2/1:0)"


async def test_get_volume_includes_description_and_access_info() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/books/v1/volumes/vol123"
        return httpx.Response(
            200,
            json={
                "id": "vol123",
                "volumeInfo": {
                    "title": "Dune",
                    "description": "Desert planet politics.",
                    "contentVersion": "1.2.3",
                },
                "accessInfo": {
                    "viewability": "PARTIAL",
                    "epub": {"isAvailable": True},
                    "pdf": {"isAvailable": False},
                    "webReaderLink": "https://play.google.com/books/reader?id=vol123",
                },
            },
        )

    client = _make_client(handler)
    vol = await client.get_volume("vol123")
    assert vol["description"] == "Desert planet politics."
    assert vol["accessInfo"]["epubAvailable"] is True
    assert vol["accessInfo"]["pdfAvailable"] is False


async def test_search_books_params_and_validation() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/books/v1/volumes"
        assert request.url.params["q"] == "intitle:Dune"
        assert request.url.params["filter"] == "ebooks"
        assert request.url.params["orderBy"] == "relevance"
        return httpx.Response(200, json={"totalItems": 1, "items": [{"id": "v1", "volumeInfo": {"title": "Dune"}}]})

    client = _make_client(handler)
    res = await client.search_books("intitle:Dune", filter="ebooks", order_by="relevance")
    assert res["returnedCount"] == 1

    with pytest.raises(ValueError, match="Invalid filter"):
        await client.search_books("Dune", filter="bad-filter")
    with pytest.raises(ValueError, match="Invalid order_by"):
        await client.search_books("Dune", order_by="bad-order")


async def test_get_and_set_reading_position() -> None:
    seen: list[tuple[str, str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, dict(request.url.params)))
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "volumeId": "vol123",
                    "gbTextPosition": "GBS.PA42",
                    "updated": "2026-12-04T20:00:00.000Z",
                },
            )
        return httpx.Response(204)

    client = _make_client(handler)
    pos = await client.get_reading_position("vol123", content_version="1.2.3")
    assert pos["gbTextPosition"] == "GBS.PA42"

    updated = await client.set_reading_position(
        "vol123",
        "GBS.PA55",
        "1.2.3",
        timestamp="2026-12-05T16:00:00.000Z",
        action="next-page",
    )
    assert updated["status"] == "updated"
    assert seen[1][0] == "POST"
    assert seen[1][1] == "/books/v1/mylibrary/readingpositions/vol123/setPosition"
    assert seen[1][2]["position"] == "GBS.PA55"
    assert seen[1][2]["action"] == "next-page"

    with pytest.raises(ValueError, match="Invalid action"):
        await client.set_reading_position("vol123", "GBS.PA55", "1.2.3", action="jump")


async def test_shelf_mutations_and_empty_bodies() -> None:
    calls: list[tuple[str, str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path, dict(request.url.params)))
        return httpx.Response(204)

    client = _make_client(handler)
    assert (await client.add_volume_to_shelf("2", "vol1"))["status"] == "added"
    assert (await client.remove_volume_from_shelf("2", "vol1"))["status"] == "removed"
    assert (await client.move_volume_in_shelf("2", "vol1", 0))["status"] == "moved"
    assert (await client.clear_shelf_volumes("1001"))["status"] == "cleared"

    assert calls == [
        ("POST", "/books/v1/mylibrary/bookshelves/2/addVolume", {"volumeId": "vol1"}),
        ("POST", "/books/v1/mylibrary/bookshelves/2/removeVolume", {"volumeId": "vol1"}),
        (
            "POST",
            "/books/v1/mylibrary/bookshelves/2/moveVolume",
            {"volumeId": "vol1", "volumePosition": "0"},
        ),
        ("POST", "/books/v1/mylibrary/bookshelves/1001/clearVolumes", {}),
    ]


async def test_http_error_parsing() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403,
            json={
                "error": {
                    "code": 403,
                    "message": "Books API has not been used in project",
                    "errors": [{"reason": "accessNotConfigured"}],
                }
            },
        )

    client = _make_client(handler)
    with pytest.raises(GoogleBooksAPIError, match="HTTP 403") as exc_info:
        await client.list_bookshelves()
    assert exc_info.value.status_code == 403
    assert "accessNotConfigured" in exc_info.value.message
