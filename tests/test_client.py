"""Unit tests for GoogleBooksClient using httpx.MockTransport."""

from __future__ import annotations

import json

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
        assert request.url.params["langRestrict"] == "en"
        assert request.url.params["printType"] == "books"
        assert request.url.params["download"] == "epub"
        return httpx.Response(200, json={"totalItems": 1, "items": [{"id": "v1", "volumeInfo": {"title": "Dune"}}]})

    client = _make_client(handler)
    res = await client.search_books(
        "intitle:Dune",
        filter="ebooks",
        order_by="relevance",
        lang_restrict="en",
        print_type="books",
        download="epub",
    )
    assert res["returnedCount"] == 1

    with pytest.raises(ValueError, match="Invalid filter"):
        await client.search_books("Dune", filter="bad-filter")
    with pytest.raises(ValueError, match="Invalid order_by"):
        await client.search_books("Dune", order_by="bad-order")
    with pytest.raises(ValueError, match="Invalid print_type"):
        await client.search_books("Dune", print_type="comics")
    with pytest.raises(ValueError, match="Invalid download"):
        await client.search_books("Dune", download="pdf")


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


async def test_list_uploaded_update_and_delete_book() -> None:
    seen: list[tuple[str, str, dict[str, str], dict | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode()) if request.content else None
        seen.append((request.method, request.url.path, dict(request.url.params), body))
        if request.url.path == "/books/v1/volumes/useruploaded":
            return httpx.Response(
                200,
                json={
                    "totalItems": 1,
                    "items": [
                        {
                            "id": "up1",
                            "volumeInfo": {"title": "My Notes.pdf"},
                            "userInfo": {"isPurchased": True, "isUploaded": True},
                        }
                    ],
                },
            )
        return httpx.Response(200, json={})

    client = _make_client(handler)
    listed = await client.list_uploaded_books(
        max_results=10, start_index=0, processing_state="COMPLETED"
    )
    assert listed["totalItems"] == 1
    assert listed["volumes"][0]["id"] == "up1"

    updated = await client.update_uploaded_book("up1", title="Clean Title", author="Author A")
    assert updated == {
        "status": "updated",
        "volumeId": "up1",
        "title": "Clean Title",
        "author": "Author A",
    }

    deleted = await client.delete_uploaded_book("up1")
    assert deleted == {"status": "deleted", "volumeId": "up1"}

    assert seen[0][2] == {
        "maxResults": "10",
        "startIndex": "0",
        "processingState": "COMPLETED",
    }
    assert seen[1][1] == "/books/v1/cloudloading/updateBook"
    assert seen[1][3] == {"volumeId": "up1", "title": "Clean Title", "author": "Author A"}
    assert seen[2][1] == "/books/v1/cloudloading/deleteBook"
    assert seen[2][2] == {"volumeId": "up1"}

    with pytest.raises(ValueError, match="At least one of title or author"):
        await client.update_uploaded_book("up1")


async def test_get_associated_volumes() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/books/v1/volumes/vol1/associated"
        assert request.url.params["association"] == "related-for-play"
        return httpx.Response(
            200,
            json={"totalItems": 1, "items": [{"id": "rel1", "volumeInfo": {"title": "Related Book"}}]},
        )

    client = _make_client(handler)
    res = await client.get_associated_volumes("vol1", association="related-for-play")
    assert res["volumeId"] == "vol1"
    assert res["volumes"][0]["id"] == "rel1"

    with pytest.raises(ValueError, match="Invalid association"):
        await client.get_associated_volumes("vol1", association="unknown")


async def test_search_my_library_pagination_dedup_and_filters() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        start = int(request.url.params["startIndex"])
        if start == 0:
            return httpx.Response(
                200,
                json={
                    "totalItems": 4,
                    "items": [
                        {
                            "id": "b1",
                            "volumeInfo": {"title": "Homo Deus", "authors": ["Yuval Noah Harari"]},
                            "userInfo": {
                                "isPurchased": True,
                                "acquiredTime": "2026-02-23T00:00:00Z",
                            },
                        },
                        {
                            "id": "b2",
                            "volumeInfo": {"title": "Neuromancer.pdf"},
                            "userInfo": {
                                "isPurchased": True,
                                "isUploaded": True,
                                "acquiredTime": "2025-09-22T00:00:00Z",
                            },
                        },
                    ],
                },
            )
        # Second page includes a duplicate ID ("b2") to verify deduplication & early-stop
        return httpx.Response(
            200,
            json={
                "totalItems": 4,
                "items": [
                    {
                        "id": "b2",
                        "volumeInfo": {"title": "Neuromancer.pdf"},
                        "userInfo": {"isPurchased": True, "isUploaded": True},
                    },
                    {
                        "id": "b3",
                        "volumeInfo": {"title": "Attachment Theory", "authors": ["Thais Gibson"]},
                        "userInfo": {
                            "isPurchased": True,
                            "acquiredTime": "2026-08-30T00:00:00Z",
                        },
                    },
                ],
            },
        )

    client = _make_client(handler)
    all_2026 = await client.search_my_library("", shelf_id="7", only_purchased=True, year="2026")
    assert all_2026["scannedCount"] == 3
    assert all_2026["matchCount"] == 2
    assert [v["id"] for v in all_2026["volumes"]] == ["b1", "b3"]

    by_author = await client.search_my_library("harari", shelf_id="7")
    assert by_author["matchCount"] == 1
    assert by_author["volumes"][0]["id"] == "b1"

    with pytest.raises(ValueError, match="cannot both be True"):
        await client.search_my_library("x", only_purchased=True, only_uploaded=True)


async def test_user_settings_and_family_sharing() -> None:
    calls: list[tuple[str, str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path, dict(request.url.params)))
        if request.url.path == "/books/v1/myconfig/getUserSettings":
            return httpx.Response(
                200,
                json={
                    "kind": "books#usersettings",
                    "notesExport": {"isEnabled": True, "folderName": "Play Books Notes"},
                    "notification": {"priceDrop": {"opted_state": "OPTED_OUT"}},
                },
            )
        if request.url.path == "/books/v1/familysharing/getFamilyInfo":
            return httpx.Response(
                200,
                json={
                    "kind": "books#familyInfo",
                    "membership": {"isInFamily": True, "role": "FAMILY_MANAGER"},
                },
            )
        return httpx.Response(200, json={})

    client = _make_client(handler)
    settings = await client.get_user_settings()
    assert settings["notesExport"]["folderName"] == "Play Books Notes"
    assert "kind" not in settings

    fam = await client.get_family_info()
    assert fam["membership"]["role"] == "FAMILY_MANAGER"

    shared = await client.share_with_family(volume_id="v1")
    unshared = await client.unshare_with_family(volume_id="v1", doc_id="d1")
    assert shared == {"status": "shared", "volumeId": "v1"}
    assert unshared == {"status": "unshared", "volumeId": "v1", "docId": "d1"}
    assert calls[2] == ("POST", "/books/v1/familysharing/share", {"volumeId": "v1"})
    assert calls[3] == (
        "POST",
        "/books/v1/familysharing/unshare",
        {"volumeId": "v1", "docId": "d1"},
    )

    with pytest.raises(ValueError, match="At least one of volume_id or doc_id"):
        await client.share_with_family()
