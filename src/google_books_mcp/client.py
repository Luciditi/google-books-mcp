"""Async HTTP client and response normalizers for the Google Books API v1."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

import httpx

from google_books_mcp.auth import get_access_token

BASE_URL = "https://www.googleapis.com/books/v1"

VALID_READING_ACTIONS = frozenset(
    {"bookmark", "chapter", "next-page", "prev-page", "scroll", "search"}
)
VALID_SEARCH_FILTERS = frozenset(
    {"partial", "full", "free-ebooks", "paid-ebooks", "ebooks"}
)
VALID_ORDER_BY = frozenset({"relevance", "newest"})


class GoogleBooksAPIError(RuntimeError):
    """Raised when the Google Books REST API returns an HTTP error."""

    def __init__(self, status_code: int, message: str) -> None:
        self.status_code = status_code
        self.message = message
        super().__init__(f"Google Books API error (HTTP {status_code}): {message}")


def _extract_isbns(identifiers: list[dict[str, Any]] | None) -> tuple[str | None, str | None]:
    isbn13: str | None = None
    isbn10: str | None = None
    for item in identifiers or []:
        id_type = item.get("type")
        value = item.get("identifier")
        if id_type == "ISBN_13" and not isbn13:
            isbn13 = value
        elif id_type == "ISBN_10" and not isbn10:
            isbn10 = value
    return isbn13, isbn10


def summarize_shelf(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize a Google Books bookshelf resource."""
    result: dict[str, Any] = {
        "id": str(raw.get("id", "")),
        "title": raw.get("title"),
        "access": raw.get("access"),
        "volumeCount": raw.get("volumeCount", 0),
        "updated": raw.get("updated"),
        "created": raw.get("created"),
        "volumesLastUpdated": raw.get("volumesLastUpdated"),
    }
    if raw.get("description"):
        result["description"] = raw["description"]
    return {k: v for k, v in result.items() if v is not None}


def summarize_reading_position(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    """Normalize a Google Books readingPosition resource."""
    if not raw:
        return None
    fields = (
        "volumeId",
        "updated",
        "epubCfiPosition",
        "gbTextPosition",
        "gbImagePosition",
        "pdfPosition",
    )
    summary = {k: raw.get(k) for k in fields if raw.get(k) is not None}
    return summary or None


def summarize_volume(
    raw: dict[str, Any],
    *,
    include_description: bool = False,
    include_access_info: bool = False,
) -> dict[str, Any]:
    """Normalize a Google Books volume resource into an LLM-friendly dict."""
    vinfo = raw.get("volumeInfo") or {}
    uinfo = raw.get("userInfo") or {}
    isbn13, isbn10 = _extract_isbns(vinfo.get("industryIdentifiers"))

    summary: dict[str, Any] = {
        "id": raw.get("id"),
        "title": vinfo.get("title"),
        "subtitle": vinfo.get("subtitle"),
        "authors": vinfo.get("authors"),
        "publisher": vinfo.get("publisher"),
        "publishedDate": vinfo.get("publishedDate"),
        "pageCount": vinfo.get("pageCount"),
        "categories": vinfo.get("categories"),
        "language": vinfo.get("language"),
        "averageRating": vinfo.get("averageRating"),
        "ratingsCount": vinfo.get("ratingsCount"),
        "contentVersion": vinfo.get("contentVersion"),
        "isbn13": isbn13,
        "isbn10": isbn10,
        "infoLink": vinfo.get("infoLink"),
    }
    if include_description and vinfo.get("description"):
        summary["description"] = vinfo["description"]

    if uinfo:
        user_summary: dict[str, Any] = {
            "isPurchased": uinfo.get("isPurchased"),
            "isPreordered": uinfo.get("isPreordered"),
            "isUploaded": uinfo.get("isUploaded"),
            "acquiredTime": uinfo.get("acquiredTime"),
            "updated": uinfo.get("updated"),
            "readingPosition": summarize_reading_position(uinfo.get("readingPosition")),
        }
        review = uinfo.get("review")
        if isinstance(review, dict):
            user_summary["review"] = {
                k: review.get(k)
                for k in ("rating", "title", "content", "date")
                if review.get(k) is not None
            }
        cleaned_user = {k: v for k, v in user_summary.items() if v is not None}
        if cleaned_user:
            summary["userInfo"] = cleaned_user

    if include_access_info:
        ainfo = raw.get("accessInfo") or {}
        if ainfo:
            epub = ainfo.get("epub") or {}
            pdf = ainfo.get("pdf") or {}
            access_summary = {
                "viewability": ainfo.get("viewability"),
                "embeddable": ainfo.get("embeddable"),
                "publicDomain": ainfo.get("publicDomain"),
                "epubAvailable": epub.get("isAvailable"),
                "pdfAvailable": pdf.get("isAvailable"),
                "webReaderLink": ainfo.get("webReaderLink"),
            }
            cleaned_access = {k: v for k, v in access_summary.items() if v is not None}
            if cleaned_access:
                summary["accessInfo"] = cleaned_access

    return {k: v for k, v in summary.items() if v is not None}


def _extract_error_message(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        text = response.text.strip()
        return text or response.reason_phrase or "Unknown error"

    err = payload.get("error")
    if isinstance(err, dict):
        msg = err.get("message")
        reasons = [
            e.get("reason")
            for e in (err.get("errors") or [])
            if isinstance(e, dict) and e.get("reason")
        ]
        if msg and reasons:
            return f"{msg} ({', '.join(reasons)})"
        if msg:
            return str(msg)
    return str(payload)


def _utc_now_rfc3339() -> str:
    now = datetime.now(timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


class GoogleBooksClient:
    """Async client for authenticated Google Books API v1 endpoints."""

    def __init__(
        self,
        *,
        token_provider: Callable[[], str] = get_access_token,
        base_url: str = BASE_URL,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 30.0,
    ) -> None:
        self._token_provider = token_provider
        self._base_url = base_url.rstrip("/")
        self._transport = transport
        self._timeout = timeout

    async def _request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        token = await asyncio.to_thread(self._token_provider)
        url = f"{self._base_url}/{path.lstrip('/')}"
        clean_params = {k: v for k, v in (params or {}).items() if v is not None}
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        }

        async with httpx.AsyncClient(
            transport=self._transport,
            timeout=self._timeout,
        ) as client:
            response = await client.request(
                method,
                url,
                params=clean_params or None,
                headers=headers,
            )

        if response.status_code >= 400:
            raise GoogleBooksAPIError(
                response.status_code, _extract_error_message(response)
            )

        if response.status_code == 204 or not response.content.strip():
            return {}

        return response.json()

    async def list_bookshelves(self) -> dict[str, Any]:
        """List all bookshelves in the authenticated user's mylibrary."""
        data = await self._request("GET", "mylibrary/bookshelves")
        items = [summarize_shelf(s) for s in data.get("items") or []]
        return {
            "totalShelves": len(items),
            "shelves": items,
        }

    async def get_bookshelf(self, shelf_id: str) -> dict[str, Any]:
        """Retrieve metadata for a single bookshelf."""
        if not shelf_id.strip():
            raise ValueError("shelf_id must not be empty.")
        safe_shelf = quote(shelf_id.strip(), safe="")
        data = await self._request("GET", f"mylibrary/bookshelves/{safe_shelf}")
        return summarize_shelf(data)

    async def list_shelf_volumes(
        self,
        shelf_id: str,
        *,
        max_results: int = 40,
        start_index: int = 0,
    ) -> dict[str, Any]:
        """List volumes on a private/public bookshelf with pagination."""
        if not shelf_id.strip():
            raise ValueError("shelf_id must not be empty.")
        if start_index < 0:
            raise ValueError("start_index must be >= 0.")
        clamped_max = max(1, min(40, max_results))
        safe_shelf = quote(shelf_id.strip(), safe="")

        data = await self._request(
            "GET",
            f"mylibrary/bookshelves/{safe_shelf}/volumes",
            params={"maxResults": clamped_max, "startIndex": start_index},
        )
        raw_items = data.get("items") or []
        volumes = [summarize_volume(v) for v in raw_items]
        total_items = int(data.get("totalItems", len(volumes)))
        return {
            "shelfId": shelf_id.strip(),
            "totalItems": total_items,
            "startIndex": start_index,
            "returnedCount": len(volumes),
            "hasMore": (start_index + len(volumes)) < total_items,
            "volumes": volumes,
        }

    async def get_volume(self, volume_id: str) -> dict[str, Any]:
        """Retrieve detailed metadata and authenticated userInfo for a volume."""
        if not volume_id.strip():
            raise ValueError("volume_id must not be empty.")
        safe_vol = quote(volume_id.strip(), safe="")
        data = await self._request("GET", f"volumes/{safe_vol}")
        return summarize_volume(
            data,
            include_description=True,
            include_access_info=True,
        )

    async def search_books(
        self,
        query: str,
        *,
        max_results: int = 10,
        start_index: int = 0,
        filter: str | None = None,
        order_by: str | None = None,
    ) -> dict[str, Any]:
        """Search Google Books volumes."""
        if not query.strip():
            raise ValueError("query must not be empty.")
        if start_index < 0:
            raise ValueError("start_index must be >= 0.")
        if filter is not None and filter not in VALID_SEARCH_FILTERS:
            raise ValueError(
                f"Invalid filter '{filter}'. Allowed: {sorted(VALID_SEARCH_FILTERS)}"
            )
        if order_by is not None and order_by not in VALID_ORDER_BY:
            raise ValueError(
                f"Invalid order_by '{order_by}'. Allowed: {sorted(VALID_ORDER_BY)}"
            )

        clamped_max = max(1, min(40, max_results))
        data = await self._request(
            "GET",
            "volumes",
            params={
                "q": query.strip(),
                "maxResults": clamped_max,
                "startIndex": start_index,
                "filter": filter,
                "orderBy": order_by,
            },
        )
        raw_items = data.get("items") or []
        volumes = [summarize_volume(v) for v in raw_items]
        total_items = int(data.get("totalItems", len(volumes)))
        return {
            "query": query.strip(),
            "totalItems": total_items,
            "startIndex": start_index,
            "returnedCount": len(volumes),
            "volumes": volumes,
        }

    async def get_reading_position(
        self,
        volume_id: str,
        *,
        content_version: str | None = None,
    ) -> dict[str, Any]:
        """Get the authenticated user's reading position for a volume."""
        if not volume_id.strip():
            raise ValueError("volume_id must not be empty.")
        safe_vol = quote(volume_id.strip(), safe="")
        data = await self._request(
            "GET",
            f"mylibrary/readingpositions/{safe_vol}",
            params={"contentVersion": content_version},
        )
        summary = summarize_reading_position(data) or {"volumeId": volume_id.strip()}
        return summary

    async def set_reading_position(
        self,
        volume_id: str,
        position: str,
        content_version: str,
        *,
        timestamp: str | None = None,
        action: str | None = None,
    ) -> dict[str, Any]:
        """Update the authenticated user's reading position for a volume."""
        if not volume_id.strip():
            raise ValueError("volume_id must not be empty.")
        if not position.strip():
            raise ValueError("position must not be empty.")
        if not content_version.strip():
            raise ValueError("content_version must not be empty.")
        if action is not None and action not in VALID_READING_ACTIONS:
            raise ValueError(
                f"Invalid action '{action}'. Allowed: {sorted(VALID_READING_ACTIONS)}"
            )

        ts = timestamp.strip() if timestamp and timestamp.strip() else _utc_now_rfc3339()
        safe_vol = quote(volume_id.strip(), safe="")
        await self._request(
            "POST",
            f"mylibrary/readingpositions/{safe_vol}/setPosition",
            params={
                "position": position.strip(),
                "contentVersion": content_version.strip(),
                "timestamp": ts,
                "action": action,
            },
        )
        return {
            "status": "updated",
            "volumeId": volume_id.strip(),
            "position": position.strip(),
            "contentVersion": content_version.strip(),
            "timestamp": ts,
            **({"action": action} if action else {}),
        }

    async def add_volume_to_shelf(self, shelf_id: str, volume_id: str) -> dict[str, Any]:
        """Add a volume to a bookshelf."""
        if not shelf_id.strip() or not volume_id.strip():
            raise ValueError("shelf_id and volume_id must not be empty.")
        safe_shelf = quote(shelf_id.strip(), safe="")
        await self._request(
            "POST",
            f"mylibrary/bookshelves/{safe_shelf}/addVolume",
            params={"volumeId": volume_id.strip()},
        )
        return {
            "status": "added",
            "shelfId": shelf_id.strip(),
            "volumeId": volume_id.strip(),
        }

    async def remove_volume_from_shelf(
        self, shelf_id: str, volume_id: str
    ) -> dict[str, Any]:
        """Remove a volume from a bookshelf."""
        if not shelf_id.strip() or not volume_id.strip():
            raise ValueError("shelf_id and volume_id must not be empty.")
        safe_shelf = quote(shelf_id.strip(), safe="")
        await self._request(
            "POST",
            f"mylibrary/bookshelves/{safe_shelf}/removeVolume",
            params={"volumeId": volume_id.strip()},
        )
        return {
            "status": "removed",
            "shelfId": shelf_id.strip(),
            "volumeId": volume_id.strip(),
        }

    async def move_volume_in_shelf(
        self, shelf_id: str, volume_id: str, volume_position: int
    ) -> dict[str, Any]:
        """Move a volume to a 0-based position within a bookshelf."""
        if not shelf_id.strip() or not volume_id.strip():
            raise ValueError("shelf_id and volume_id must not be empty.")
        if volume_position < 0:
            raise ValueError("volume_position must be >= 0.")
        safe_shelf = quote(shelf_id.strip(), safe="")
        await self._request(
            "POST",
            f"mylibrary/bookshelves/{safe_shelf}/moveVolume",
            params={
                "volumeId": volume_id.strip(),
                "volumePosition": volume_position,
            },
        )
        return {
            "status": "moved",
            "shelfId": shelf_id.strip(),
            "volumeId": volume_id.strip(),
            "volumePosition": volume_position,
        }

    async def clear_shelf_volumes(self, shelf_id: str) -> dict[str, Any]:
        """Remove all volumes from a bookshelf."""
        if not shelf_id.strip():
            raise ValueError("shelf_id must not be empty.")
        safe_shelf = quote(shelf_id.strip(), safe="")
        await self._request(
            "POST",
            f"mylibrary/bookshelves/{safe_shelf}/clearVolumes",
        )
        return {
            "status": "cleared",
            "shelfId": shelf_id.strip(),
        }
