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
VALID_PRINT_TYPES = frozenset({"all", "books", "magazines"})
VALID_DOWNLOAD_FORMATS = frozenset({"epub"})
VALID_ASSOCIATIONS = frozenset({"end-of-sample", "end-of-volume", "related-for-play"})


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
        "seriesInfo": vinfo.get("seriesInfo"),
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


def summarize_annotation(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize a Google Books Annotation resource."""
    fields = (
        "id",
        "volumeId",
        "layerId",
        "selectedText",
        "data",
        "highlightStyle",
        "pageIds",
        "created",
        "updated",
        "deleted",
        "clientVersionRanges",
        "currentVersionRanges",
    )
    return {k: raw.get(k) for k in fields if raw.get(k) is not None}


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
        json_body: dict[str, Any] | None = None,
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
                json=json_body,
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
        lang_restrict: str | None = None,
        print_type: str | None = None,
        download: str | None = None,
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
        if print_type is not None and print_type not in VALID_PRINT_TYPES:
            raise ValueError(
                f"Invalid print_type '{print_type}'. Allowed: {sorted(VALID_PRINT_TYPES)}"
            )
        if download is not None and download not in VALID_DOWNLOAD_FORMATS:
            raise ValueError(
                f"Invalid download '{download}'. Allowed: {sorted(VALID_DOWNLOAD_FORMATS)}"
            )

        clamped_max = max(1, min(40, max_results))
        clean_lang = lang_restrict.strip() if lang_restrict and lang_restrict.strip() else None
        data = await self._request(
            "GET",
            "volumes",
            params={
                "q": query.strip(),
                "maxResults": clamped_max,
                "startIndex": start_index,
                "filter": filter,
                "orderBy": order_by,
                "langRestrict": clean_lang,
                "printType": print_type,
                "download": download,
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

    async def list_uploaded_books(
        self,
        *,
        max_results: int = 40,
        start_index: int = 0,
        processing_state: str | None = None,
    ) -> dict[str, Any]:
        """List user-uploaded EPUBs/PDFs in the authenticated account."""
        if start_index < 0:
            raise ValueError("start_index must be >= 0.")
        clamped_max = max(1, min(40, max_results))
        clean_state = (
            processing_state.strip()
            if processing_state and processing_state.strip()
            else None
        )
        data = await self._request(
            "GET",
            "volumes/useruploaded",
            params={
                "maxResults": clamped_max,
                "startIndex": start_index,
                "processingState": clean_state,
            },
        )
        raw_items = data.get("items") or []
        volumes = [summarize_volume(v) for v in raw_items]
        total_items = int(data.get("totalItems", len(volumes)))
        return {
            "totalItems": total_items,
            "startIndex": start_index,
            "returnedCount": len(volumes),
            "hasMore": (start_index + len(volumes)) < total_items,
            "volumes": volumes,
        }

    async def update_uploaded_book(
        self,
        volume_id: str,
        *,
        title: str | None = None,
        author: str | None = None,
    ) -> dict[str, Any]:
        """Update title and/or author metadata for a user-uploaded volume."""
        clean_id = volume_id.strip()
        if not clean_id:
            raise ValueError("volume_id must not be empty.")
        clean_title = title.strip() if title and title.strip() else None
        clean_author = author.strip() if author and author.strip() else None
        if not clean_title and not clean_author:
            raise ValueError("At least one of title or author must be provided.")

        body: dict[str, Any] = {"volumeId": clean_id}
        if clean_title:
            body["title"] = clean_title
        if clean_author:
            body["author"] = clean_author

        await self._request("POST", "cloudloading/updateBook", json_body=body)
        return {
            "status": "updated",
            **body,
        }

    async def delete_uploaded_book(self, volume_id: str) -> dict[str, Any]:
        """Delete a user-uploaded book and its contents."""
        clean_id = volume_id.strip()
        if not clean_id:
            raise ValueError("volume_id must not be empty.")
        await self._request(
            "POST",
            "cloudloading/deleteBook",
            params={"volumeId": clean_id},
        )
        return {
            "status": "deleted",
            "volumeId": clean_id,
        }

    async def get_associated_volumes(
        self,
        volume_id: str,
        *,
        association: str | None = None,
    ) -> dict[str, Any]:
        """Retrieve volumes related to or associated with a given volume."""
        clean_id = volume_id.strip()
        if not clean_id:
            raise ValueError("volume_id must not be empty.")
        if association is not None and association not in VALID_ASSOCIATIONS:
            raise ValueError(
                f"Invalid association '{association}'. Allowed: {sorted(VALID_ASSOCIATIONS)}"
            )
        safe_vol = quote(clean_id, safe="")
        data = await self._request(
            "GET",
            f"volumes/{safe_vol}/associated",
            params={"association": association},
        )
        raw_items = data.get("items") or []
        volumes = [summarize_volume(v) for v in raw_items]
        total_items = int(data.get("totalItems", len(volumes)))
        return {
            "volumeId": clean_id,
            "totalItems": total_items,
            "returnedCount": len(volumes),
            "volumes": volumes,
        }

    async def search_my_library(
        self,
        query: str = "",
        *,
        shelf_id: str = "7",
        only_purchased: bool = False,
        only_uploaded: bool = False,
        year: str | None = None,
        max_matches: int = 50,
        max_pages: int = 15,
    ) -> dict[str, Any]:
        """Auto-paginate a personal shelf and filter volumes by text, type, or year."""
        if only_purchased and only_uploaded:
            raise ValueError("only_purchased and only_uploaded cannot both be True.")
        if max_matches < 1:
            raise ValueError("max_matches must be >= 1.")
        if max_pages < 1 or max_pages > 50:
            raise ValueError("max_pages must be between 1 and 50.")

        clean_shelf = shelf_id.strip()
        if not clean_shelf:
            raise ValueError("shelf_id must not be empty.")
        clean_query = query.strip().lower()
        clean_year = year.strip() if year and year.strip() else None

        seen_ids: set[str] = set()
        matches: list[dict[str, Any]] = []
        truncated = False
        start_index = 0

        for _ in range(max_pages):
            if only_uploaded and clean_shelf == "7":
                page = await self.list_uploaded_books(
                    max_results=40, start_index=start_index
                )
            else:
                page = await self.list_shelf_volumes(
                    clean_shelf, max_results=40, start_index=start_index
                )

            page_volumes = page.get("volumes") or []
            if not page_volumes:
                break

            new_in_page = 0
            for vol in page_volumes:
                vid = vol.get("id")
                if vid:
                    if vid in seen_ids:
                        continue
                    seen_ids.add(vid)
                new_in_page += 1

                uinfo = vol.get("userInfo") or {}
                if only_purchased and not (
                    uinfo.get("isPurchased") is True and not uinfo.get("isUploaded")
                ):
                    continue
                if only_uploaded and uinfo.get("isUploaded") is not True:
                    continue
                if clean_year:
                    ts = uinfo.get("acquiredTime") or uinfo.get("updated") or ""
                    if not ts.startswith(clean_year):
                        continue
                if clean_query:
                    haystack_parts = [
                        vol.get("title") or "",
                        vol.get("subtitle") or "",
                        " ".join(vol.get("authors") or []),
                        " ".join(vol.get("categories") or []),
                        vol.get("publisher") or "",
                        vol.get("isbn13") or "",
                        vol.get("isbn10") or "",
                    ]
                    if clean_query not in " ".join(haystack_parts).lower():
                        continue

                matches.append(vol)
                if len(matches) >= max_matches:
                    truncated = True
                    break

            if truncated or new_in_page == 0 or not page.get("hasMore"):
                break
            start_index += len(page_volumes)

        return {
            "shelfId": clean_shelf,
            "query": query.strip(),
            "scannedCount": len(seen_ids),
            "matchCount": len(matches),
            "truncated": truncated,
            "volumes": matches,
        }

    async def get_user_settings(self) -> dict[str, Any]:
        """Retrieve the authenticated user's Google Books settings."""
        data = await self._request("GET", "myconfig/getUserSettings")
        return {
            k: data[k]
            for k in ("notesExport", "notification")
            if k in data and data[k] is not None
        }

    async def get_family_info(self) -> dict[str, Any]:
        """Retrieve Google Play Family Library membership info for the account."""
        data = await self._request("GET", "familysharing/getFamilyInfo")
        if "membership" in data and data["membership"] is not None:
            return {"membership": data["membership"]}
        return {}

    async def _set_family_sharing(
        self,
        action: str,
        *,
        volume_id: str | None = None,
        doc_id: str | None = None,
    ) -> dict[str, Any]:
        clean_vol = volume_id.strip() if volume_id and volume_id.strip() else None
        clean_doc = doc_id.strip() if doc_id and doc_id.strip() else None
        if not clean_vol and not clean_doc:
            raise ValueError("At least one of volume_id or doc_id must be provided.")
        await self._request(
            "POST",
            f"familysharing/{action}",
            params={"volumeId": clean_vol, "docId": clean_doc},
        )
        result: dict[str, Any] = {
            "status": "shared" if action == "share" else "unshared",
        }
        if clean_vol:
            result["volumeId"] = clean_vol
        if clean_doc:
            result["docId"] = clean_doc
        return result

    async def share_with_family(
        self,
        *,
        volume_id: str | None = None,
        doc_id: str | None = None,
    ) -> dict[str, Any]:
        """Share an eligible volume with the user's Google Family Library."""
        return await self._set_family_sharing(
            "share", volume_id=volume_id, doc_id=doc_id
        )

    async def unshare_with_family(
        self,
        *,
        volume_id: str | None = None,
        doc_id: str | None = None,
    ) -> dict[str, Any]:
        """Stop sharing a volume with the user's Google Family Library."""
        return await self._set_family_sharing(
            "unshare", volume_id=volume_id, doc_id=doc_id
        )

    async def get_series(self, series_ids: list[str]) -> dict[str, Any]:
        """Retrieve metadata for one or more book series by series ID."""
        clean_ids = [s.strip() for s in series_ids if s and s.strip()]
        if not clean_ids:
            raise ValueError("series_ids must contain at least one non-empty ID.")
        data = await self._request(
            "GET",
            "series/get",
            params={"series_id": clean_ids},
        )
        series = data.get("series") or []
        return {
            "totalSeries": len(series),
            "series": series,
        }

    async def get_series_membership(
        self,
        series_id: str,
        *,
        page_size: int | None = None,
        page_token: str | None = None,
    ) -> dict[str, Any]:
        """List volumes belonging to a book series."""
        clean_id = series_id.strip()
        if not clean_id:
            raise ValueError("series_id must not be empty.")
        if page_size is not None and page_size < 1:
            raise ValueError("page_size must be >= 1.")
        clean_token = page_token.strip() if page_token and page_token.strip() else None

        data = await self._request(
            "GET",
            "series/membership/get",
            params={
                "series_id": clean_id,
                "page_size": page_size,
                "page_token": clean_token,
            },
        )
        volumes = [summarize_volume(v) for v in data.get("member") or []]
        result: dict[str, Any] = {
            "seriesId": clean_id,
            "returnedCount": len(volumes),
            "volumes": volumes,
        }
        if data.get("nextPageToken"):
            result["nextPageToken"] = data["nextPageToken"]
        return result

    async def list_user_bookshelves(self, user_id: str) -> dict[str, Any]:
        """List public bookshelves belonging to a specified Google Books user."""
        clean_user = user_id.strip()
        if not clean_user:
            raise ValueError("user_id must not be empty.")
        safe_user = quote(clean_user, safe="")
        data = await self._request("GET", f"users/{safe_user}/bookshelves")
        items = [summarize_shelf(s) for s in data.get("items") or []]
        return {
            "userId": clean_user,
            "totalShelves": len(items),
            "shelves": items,
        }

    async def get_user_bookshelf(self, user_id: str, shelf_id: str) -> dict[str, Any]:
        """Retrieve metadata for a specific public bookshelf of a user."""
        clean_user = user_id.strip()
        clean_shelf = shelf_id.strip()
        if not clean_user or not clean_shelf:
            raise ValueError("user_id and shelf_id must not be empty.")
        safe_user = quote(clean_user, safe="")
        safe_shelf = quote(clean_shelf, safe="")
        data = await self._request(
            "GET", f"users/{safe_user}/bookshelves/{safe_shelf}"
        )
        return summarize_shelf(data)

    async def list_user_shelf_volumes(
        self,
        user_id: str,
        shelf_id: str,
        *,
        max_results: int = 40,
        start_index: int = 0,
    ) -> dict[str, Any]:
        """List volumes on a public bookshelf belonging to another user."""
        clean_user = user_id.strip()
        clean_shelf = shelf_id.strip()
        if not clean_user or not clean_shelf:
            raise ValueError("user_id and shelf_id must not be empty.")
        if start_index < 0:
            raise ValueError("start_index must be >= 0.")
        clamped_max = max(1, min(40, max_results))
        safe_user = quote(clean_user, safe="")
        safe_shelf = quote(clean_shelf, safe="")
        data = await self._request(
            "GET",
            f"users/{safe_user}/bookshelves/{safe_shelf}/volumes",
            params={"maxResults": clamped_max, "startIndex": start_index},
        )
        raw_items = data.get("items") or []
        volumes = [summarize_volume(v) for v in raw_items]
        total_items = int(data.get("totalItems", len(volumes)))
        return {
            "userId": clean_user,
            "shelfId": clean_shelf,
            "totalItems": total_items,
            "startIndex": start_index,
            "returnedCount": len(volumes),
            "hasMore": (start_index + len(volumes)) < total_items,
            "volumes": volumes,
        }

    async def add_uploaded_book(
        self,
        *,
        drive_document_id: str | None = None,
        name: str | None = None,
        mime_type: str | None = None,
        upload_client_token: str | None = None,
    ) -> dict[str, Any]:
        """Import a user-uploaded EPUB/PDF into Google Play Books."""
        clean_drive = (
            drive_document_id.strip()
            if drive_document_id and drive_document_id.strip()
            else None
        )
        clean_name = name.strip() if name and name.strip() else None
        clean_mime = mime_type.strip() if mime_type and mime_type.strip() else None
        clean_token = (
            upload_client_token.strip()
            if upload_client_token and upload_client_token.strip()
            else None
        )
        if bool(clean_drive) == bool(clean_token):
            raise ValueError(
                "Provide exactly one of drive_document_id or upload_client_token."
            )
        if not clean_drive and (clean_name or clean_mime):
            raise ValueError(
                "name and mime_type can only be set when drive_document_id is provided."
            )

        data = await self._request(
            "POST",
            "cloudloading/addBook",
            params={
                "drive_document_id": clean_drive,
                "name": clean_name,
                "mime_type": clean_mime,
                "upload_client_token": clean_token,
            },
        )
        return {"status": "added", **data}

    async def update_user_settings(
        self,
        *,
        notes_export_enabled: bool | None = None,
        notes_export_folder_name: str | None = None,
        notification: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Update Google Books account settings (Drive notes export and/or notifications)."""
        body: dict[str, Any] = {}
        clean_folder = (
            notes_export_folder_name.strip()
            if notes_export_folder_name and notes_export_folder_name.strip()
            else None
        )
        if notes_export_enabled is not None or clean_folder is not None:
            notes_export: dict[str, Any] = {}
            if notes_export_enabled is not None:
                notes_export["isEnabled"] = notes_export_enabled
            if clean_folder is not None:
                notes_export["folderName"] = clean_folder
            body["notesExport"] = notes_export
        if notification is not None:
            body["notification"] = notification
        if not body:
            raise ValueError(
                "Provide at least one setting to update (notes_export_enabled, "
                "notes_export_folder_name, or notification)."
            )

        data = await self._request(
            "POST",
            "myconfig/updateUserSettings",
            json_body=body,
        )
        result_fields = {
            k: data[k]
            for k in ("notesExport", "notification")
            if k in data and data[k] is not None
        }
        return {"status": "updated", **(result_fields or body)}

    async def list_annotations(
        self,
        *,
        volume_id: str | None = None,
        content_version: str | None = None,
        layer_id: str | None = None,
        max_results: int = 40,
        page_token: str | None = None,
        show_deleted: bool | None = None,
        updated_min: str | None = None,
        updated_max: str | None = None,
    ) -> dict[str, Any]:
        """List private annotations (notes, highlights, bookmarks) in mylibrary."""
        clamped_max = max(1, min(40, max_results))
        clean_vol = volume_id.strip() if volume_id and volume_id.strip() else None
        clean_cv = (
            content_version.strip()
            if content_version and content_version.strip()
            else None
        )
        clean_layer = layer_id.strip() if layer_id and layer_id.strip() else None
        clean_page = page_token.strip() if page_token and page_token.strip() else None
        clean_umin = (
            updated_min.strip() if updated_min and updated_min.strip() else None
        )
        clean_umax = (
            updated_max.strip() if updated_max and updated_max.strip() else None
        )

        data = await self._request(
            "GET",
            "mylibrary/annotations",
            params={
                "volumeId": clean_vol,
                "contentVersion": clean_cv,
                "layerId": clean_layer,
                "maxResults": clamped_max,
                "pageToken": clean_page,
                "showDeleted": (
                    "true" if show_deleted else "false"
                )
                if show_deleted is not None
                else None,
                "updatedMin": clean_umin,
                "updatedMax": clean_umax,
            },
        )
        annotations = [summarize_annotation(a) for a in data.get("items") or []]
        result: dict[str, Any] = {
            "totalItems": int(data.get("totalItems", len(annotations))),
            "returnedCount": len(annotations),
            "annotations": annotations,
        }
        if data.get("nextPageToken"):
            result["nextPageToken"] = data["nextPageToken"]
        return result

    async def create_annotation(
        self,
        volume_id: str,
        *,
        layer_id: str = "notes",
        selected_text: str | None = None,
        data: str | None = None,
        highlight_style: str | None = None,
        client_version_ranges: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Create a new annotation (note/highlight) in mylibrary."""
        clean_vol = volume_id.strip()
        clean_layer = layer_id.strip()
        if not clean_vol:
            raise ValueError("volume_id must not be empty.")
        if not clean_layer:
            raise ValueError("layer_id must not be empty.")

        body: dict[str, Any] = {
            "volumeId": clean_vol,
            "layerId": clean_layer,
        }
        if selected_text is not None:
            body["selectedText"] = selected_text
        if data is not None:
            body["data"] = data
        if highlight_style is not None and highlight_style.strip():
            body["highlightStyle"] = highlight_style.strip()
        if client_version_ranges is not None:
            body["clientVersionRanges"] = client_version_ranges

        resp = await self._request("POST", "mylibrary/annotations", json_body=body)
        if resp:
            return summarize_annotation(resp)
        return {"status": "created", **body}

    async def update_annotation(
        self,
        annotation_id: str,
        *,
        selected_text: str | None = None,
        data: str | None = None,
        highlight_style: str | None = None,
        deleted: bool | None = None,
    ) -> dict[str, Any]:
        """Update an existing annotation in mylibrary."""
        clean_id = annotation_id.strip()
        if not clean_id:
            raise ValueError("annotation_id must not be empty.")

        body: dict[str, Any] = {}
        if selected_text is not None:
            body["selectedText"] = selected_text
        if data is not None:
            body["data"] = data
        if highlight_style is not None and highlight_style.strip():
            body["highlightStyle"] = highlight_style.strip()
        if deleted is not None:
            body["deleted"] = deleted
        if not body:
            raise ValueError(
                "Provide at least one field to update (selected_text, data, "
                "highlight_style, or deleted)."
            )

        safe_id = quote(clean_id, safe="")
        resp = await self._request(
            "PUT", f"mylibrary/annotations/{safe_id}", json_body=body
        )
        if resp:
            return summarize_annotation(resp)
        return {"status": "updated", "id": clean_id, **body}

    async def delete_annotation(self, annotation_id: str) -> dict[str, Any]:
        """Delete an annotation from mylibrary."""
        clean_id = annotation_id.strip()
        if not clean_id:
            raise ValueError("annotation_id must not be empty.")
        safe_id = quote(clean_id, safe="")
        await self._request("DELETE", f"mylibrary/annotations/{safe_id}")
        return {
            "status": "deleted",
            "annotationId": clean_id,
        }
