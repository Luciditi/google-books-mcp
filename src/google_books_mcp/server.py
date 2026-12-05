"""MCP server and CLI entry point for Google Books / Play Books mylibrary."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from google_books_mcp.auth import (
    AuthConfigError,
    AuthRequiredError,
    BackgroundOAuthManager,
    get_auth_status,
    run_interactive_auth,
)
from google_books_mcp.client import GoogleBooksAPIError, GoogleBooksClient

ALLOW_CLEAR_SHELF_ENV = "GOOGLE_BOOKS_ALLOW_CLEAR_SHELF"
ALLOW_DELETE_UPLOADED_ENV = "GOOGLE_BOOKS_ALLOW_DELETE_UPLOADED"


def _is_truthy_env(name: str) -> bool:
    raw = os.environ.get(name, "false").strip().lower()
    return raw in {"1", "true", "yes"}


def is_clear_shelf_enabled() -> bool:
    """Return True only if GOOGLE_BOOKS_ALLOW_CLEAR_SHELF is set to a truthy value."""
    return _is_truthy_env(ALLOW_CLEAR_SHELF_ENV)


def is_delete_uploaded_enabled() -> bool:
    """Return True only if GOOGLE_BOOKS_ALLOW_DELETE_UPLOADED is set to a truthy value."""
    return _is_truthy_env(ALLOW_DELETE_UPLOADED_ENV)


def create_server(
    client: GoogleBooksClient | None = None,
    *,
    allow_clear_shelf: bool | None = None,
    allow_delete_uploaded: bool | None = None,
    auth_manager: BackgroundOAuthManager | None = None,
) -> MCPServer:
    """Create and configure the Google Books MCPServer instance."""
    books = client or GoogleBooksClient()
    manager = auth_manager or BackgroundOAuthManager()
    clear_enabled = (
        is_clear_shelf_enabled() if allow_clear_shelf is None else allow_clear_shelf
    )
    delete_enabled = (
        is_delete_uploaded_enabled()
        if allow_delete_uploaded is None
        else allow_delete_uploaded
    )

    mcp = MCPServer("google-books")

    async def _run(coro: Any) -> dict[str, Any]:
        try:
            return await coro
        except (AuthConfigError, AuthRequiredError, GoogleBooksAPIError, ValueError) as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool()
    async def auth_status() -> dict[str, Any]:
        """Check Google Books OAuth configuration, token status, and any pending browser sign-in."""
        return {
            **get_auth_status(),
            "pendingAuth": manager.status(),
        }

    @mcp.tool()
    async def auth_start(
        open_browser: bool = True,
        timeout_seconds: int = 300,
    ) -> dict[str, Any]:
        """Start an in-session Google OAuth 2.0 browser sign-in flow for Google Books.

        Starts a temporary local loopback callback listener, optionally opens your browser to
        Google's consent screen, and returns the authorization URL immediately. Once you
        approve in the browser, token.json is saved automatically.

        Args:
            open_browser: Whether to open the authorization URL in your default browser (default True).
            timeout_seconds: How long the local callback listener stays open (10-900s, default 300).
        """
        return await _run(
            asyncio.to_thread(
                manager.start,
                open_browser=open_browser,
                timeout_seconds=timeout_seconds,
            )
        )

    @mcp.tool()
    async def list_bookshelves() -> dict[str, Any]:
        """List all Google Play Books / Google Books bookshelves in your personal mylibrary.

        Built-in shelf IDs:
          0 = Favorites, 1 = Purchased, 2 = To Read, 3 = Reading Now,
          4 = Have Read, 5 = Reviewed, 6 = Recently Viewed,
          7 = My Google eBooks, 8 = Books for You, 9 = Browsing History.
        Custom shelves from legacy books.google.com have IDs >= 1001 (modern
        Google Play Books app custom shelves are not exposed by Google's API).

        Note: volumeCount on shelves 1 (Purchased) and 7 (My Google eBooks) is
        often stale; call list_shelf_volumes directly to fetch full Play Store
        purchases (shelf 1) and all purchases + uploads (shelf 7). Shelf 9
        returns HTTP 404 on volume listing.
        """
        return await _run(books.list_bookshelves())

    @mcp.tool()
    async def get_bookshelf(shelf_id: str) -> dict[str, Any]:
        """Get metadata (title, access, volumeCount, updated timestamps) for a single bookshelf.

        Args:
            shelf_id: Bookshelf ID (e.g., "3" for Reading Now, "7" for My Google eBooks).
        """
        return await _run(books.get_bookshelf(shelf_id))

    @mcp.tool()
    async def list_shelf_volumes(
        shelf_id: str,
        max_results: int = 40,
        start_index: int = 0,
    ) -> dict[str, Any]:
        """List books on a personal bookshelf along with userInfo and readingPosition metadata.

        Args:
            shelf_id: Bookshelf ID (e.g., "0" Favorites, "2" To Read, "3" Reading Now,
                "4" Have Read, "7" My Google eBooks, or a custom shelf ID).
            max_results: Number of volumes to return per page (1-40, default 40).
            start_index: Zero-based pagination offset (default 0).
        """
        return await _run(
            books.list_shelf_volumes(
                shelf_id,
                max_results=max_results,
                start_index=start_index,
            )
        )

    @mcp.tool()
    async def get_volume(volume_id: str) -> dict[str, Any]:
        """Get full details for a book volume, including description, contentVersion, accessInfo, and your userInfo/readingPosition.

        Args:
            volume_id: Google Books volume ID.
        """
        return await _run(books.get_volume(volume_id))

    @mcp.tool()
    async def search_books(
        query: str,
        max_results: int = 10,
        start_index: int = 0,
        filter: str | None = None,
        order_by: str | None = None,
        lang_restrict: str | None = None,
        print_type: str | None = None,
        download: str | None = None,
    ) -> dict[str, Any]:
        """Search the Google Books catalog.

        Args:
            query: Search query (supports qualifiers like intitle:, inauthor:, isbn:, subject:).
            max_results: Maximum results to return (1-40, default 10).
            start_index: Zero-based pagination offset (default 0).
            filter: Optional filter: partial, full, free-ebooks, paid-ebooks, or ebooks.
            order_by: Optional sort order: relevance or newest.
            lang_restrict: Optional ISO-639-1 two-letter language code (e.g., "en").
            print_type: Optional publication type: all, books, or magazines.
            download: Optional format filter: "epub" for downloadable EPUBs.
        """
        return await _run(
            books.search_books(
                query,
                max_results=max_results,
                start_index=start_index,
                filter=filter,
                order_by=order_by,
                lang_restrict=lang_restrict,
                print_type=print_type,
                download=download,
            )
        )

    @mcp.tool()
    async def list_uploaded_books(
        max_results: int = 40,
        start_index: int = 0,
        processing_state: str | None = None,
    ) -> dict[str, Any]:
        """List your user-uploaded EPUB and PDF files in Google Play Books.

        Args:
            max_results: Number of volumes to return per page (1-40, default 40).
            start_index: Zero-based pagination offset (default 0).
            processing_state: Optional upload processing state filter.
        """
        return await _run(
            books.list_uploaded_books(
                max_results=max_results,
                start_index=start_index,
                processing_state=processing_state,
            )
        )

    @mcp.tool()
    async def update_uploaded_book(
        volume_id: str,
        title: str | None = None,
        author: str | None = None,
    ) -> dict[str, Any]:
        """Update title and/or author metadata for a user-uploaded book.

        Args:
            volume_id: Google Books volume ID of the uploaded book.
            title: New title to set (optional if author is provided).
            author: New author string to set (optional if title is provided).
        """
        return await _run(
            books.update_uploaded_book(volume_id, title=title, author=author)
        )

    @mcp.tool()
    async def get_associated_volumes(
        volume_id: str,
        association: str | None = None,
    ) -> dict[str, Any]:
        """Get books related to or associated with a given volume.

        Args:
            volume_id: Google Books volume ID.
            association: Optional association type: end-of-sample, end-of-volume, or related-for-play.
        """
        return await _run(
            books.get_associated_volumes(volume_id, association=association)
        )

    @mcp.tool()
    async def search_my_library(
        query: str = "",
        shelf_id: str = "7",
        only_purchased: bool = False,
        only_uploaded: bool = False,
        year: str | None = None,
        max_matches: int = 50,
    ) -> dict[str, Any]:
        """Search and filter across your personal Play Books library in one call.

        Auto-paginates and deduplicates volumes from the target shelf (defaults to
        shelf "7" My Google eBooks, which contains both Play Store purchases and
        uploaded EPUBs/PDFs).

        Args:
            query: Case-insensitive text filter matched against title, subtitle,
                authors, categories, publisher, and ISBNs (empty string matches all).
            shelf_id: Shelf ID to scan (default "7" My Google eBooks; "1" Purchased,
                "4" Have Read, etc.).
            only_purchased: Restrict to Play Store purchases (excludes uploads).
            only_uploaded: Restrict to user-uploaded EPUBs/PDFs.
            year: Optional acquisition/update year prefix (e.g., "2026").
            max_matches: Maximum matching volumes to return (default 50).
        """
        return await _run(
            books.search_my_library(
                query,
                shelf_id=shelf_id,
                only_purchased=only_purchased,
                only_uploaded=only_uploaded,
                year=year,
                max_matches=max_matches,
            )
        )

    @mcp.tool()
    async def get_user_settings() -> dict[str, Any]:
        """Get your Google Books account settings (including Drive notes export status and notification prefs)."""
        return await _run(books.get_user_settings())

    @mcp.tool()
    async def get_family_info() -> dict[str, Any]:
        """Get Google Play Family Library membership details for your account."""
        return await _run(books.get_family_info())

    @mcp.tool()
    async def share_with_family(
        volume_id: str | None = None,
        doc_id: str | None = None,
    ) -> dict[str, Any]:
        """Share an eligible purchased volume with your Google Family Library.

        Args:
            volume_id: Google Books volume ID (at least one of volume_id or doc_id required).
            doc_id: Document ID associated with the volume.
        """
        return await _run(
            books.share_with_family(volume_id=volume_id, doc_id=doc_id)
        )

    @mcp.tool()
    async def unshare_with_family(
        volume_id: str | None = None,
        doc_id: str | None = None,
    ) -> dict[str, Any]:
        """Stop sharing a volume with your Google Family Library.

        Args:
            volume_id: Google Books volume ID (at least one of volume_id or doc_id required).
            doc_id: Document ID associated with the volume.
        """
        return await _run(
            books.unshare_with_family(volume_id=volume_id, doc_id=doc_id)
        )

    @mcp.tool()
    async def get_reading_position(
        volume_id: str,
        content_version: str | None = None,
    ) -> dict[str, Any]:
        """Get your latest reading position for a volume.

        Returns the last-read timestamp (`updated`) and format-specific locators
        (`epubCfiPosition`, `gbTextPosition`, `gbImagePosition`, or `pdfPosition`).
        Note: Google currently returns HTTP 501 (notImplemented) on this endpoint
        for most consumer accounts.

        Args:
            volume_id: Google Books volume ID.
            content_version: Optional volume contentVersion string.
        """
        return await _run(
            books.get_reading_position(
                volume_id,
                content_version=content_version,
            )
        )

    @mcp.tool()
    async def set_reading_position(
        volume_id: str,
        position: str,
        content_version: str,
        timestamp: str | None = None,
        action: str | None = None,
    ) -> dict[str, Any]:
        """Update your reading position for a volume in mylibrary.

        Note: Google currently returns HTTP 501 (notImplemented) on
        /mylibrary/readingpositions for most consumer accounts.

        Args:
            volume_id: Google Books volume ID.
            position: Format-specific position locator (e.g., EPUB CFI or text position).
            content_version: Volume contentVersion (retrieve via get_volume).
            timestamp: Optional RFC 3339 UTC timestamp; defaults to current UTC time.
            action: Optional action: bookmark, chapter, next-page, prev-page, scroll, or search.
        """
        return await _run(
            books.set_reading_position(
                volume_id,
                position,
                content_version,
                timestamp=timestamp,
                action=action,
            )
        )

    @mcp.tool()
    async def add_volume_to_shelf(shelf_id: str, volume_id: str) -> dict[str, Any]:
        """Add a book volume to one of your bookshelves.

        Args:
            shelf_id: Target bookshelf ID.
            volume_id: Google Books volume ID to add.
        """
        return await _run(books.add_volume_to_shelf(shelf_id, volume_id))

    @mcp.tool()
    async def remove_volume_from_shelf(shelf_id: str, volume_id: str) -> dict[str, Any]:
        """Remove a book volume from one of your bookshelves.

        Args:
            shelf_id: Target bookshelf ID.
            volume_id: Google Books volume ID to remove.
        """
        return await _run(books.remove_volume_from_shelf(shelf_id, volume_id))

    @mcp.tool()
    async def move_volume_in_shelf(
        shelf_id: str,
        volume_id: str,
        volume_position: int,
    ) -> dict[str, Any]:
        """Move a volume to a specific 0-based index within a bookshelf.

        Args:
            shelf_id: Bookshelf ID containing the volume.
            volume_id: Google Books volume ID to move.
            volume_position: Zero-based target position on the shelf (0 = first).
        """
        return await _run(
            books.move_volume_in_shelf(shelf_id, volume_id, volume_position)
        )

    @mcp.tool()
    async def get_series(series_ids: list[str]) -> dict[str, Any]:
        """Get metadata for one or more book series by series ID.

        Args:
            series_ids: List of Google Books series IDs (discoverable via volume `seriesInfo`).
        """
        return await _run(books.get_series(series_ids))

    @mcp.tool()
    async def get_series_membership(
        series_id: str,
        page_size: int | None = None,
        page_token: str | None = None,
    ) -> dict[str, Any]:
        """List all books belonging to a Google Books series.

        Args:
            series_id: Google Books series ID.
            page_size: Optional maximum number of volumes per page.
            page_token: Optional pagination token from a previous response.
        """
        return await _run(
            books.get_series_membership(
                series_id,
                page_size=page_size,
                page_token=page_token,
            )
        )

    @mcp.tool()
    async def list_user_bookshelves(user_id: str) -> dict[str, Any]:
        """List public bookshelves belonging to a Google Books user ID.

        Args:
            user_id: Numeric Google Books user ID.
        """
        return await _run(books.list_user_bookshelves(user_id))

    @mcp.tool()
    async def get_user_bookshelf(user_id: str, shelf_id: str) -> dict[str, Any]:
        """Get metadata for a specific public bookshelf of another user.

        Args:
            user_id: Numeric Google Books user ID.
            shelf_id: Bookshelf ID.
        """
        return await _run(books.get_user_bookshelf(user_id, shelf_id))

    @mcp.tool()
    async def list_user_shelf_volumes(
        user_id: str,
        shelf_id: str,
        max_results: int = 40,
        start_index: int = 0,
    ) -> dict[str, Any]:
        """List volumes on another user's public Google Books bookshelf.

        Args:
            user_id: Numeric Google Books user ID.
            shelf_id: Bookshelf ID.
            max_results: Number of volumes to return per page (1-40, default 40).
            start_index: Zero-based pagination offset (default 0).
        """
        return await _run(
            books.list_user_shelf_volumes(
                user_id,
                shelf_id,
                max_results=max_results,
                start_index=start_index,
            )
        )

    @mcp.tool()
    async def add_uploaded_book(
        drive_document_id: str | None = None,
        name: str | None = None,
        mime_type: str | None = None,
        upload_client_token: str | None = None,
    ) -> dict[str, Any]:
        """Import an EPUB or PDF into Google Play Books from Google Drive or an upload token.

        Args:
            drive_document_id: Google Drive file ID to import (mutually exclusive with upload_client_token).
            name: Optional document display name (only valid with drive_document_id).
            mime_type: Optional MIME type, e.g. "application/epub+zip" or "application/pdf" (only with drive_document_id).
            upload_client_token: Scotty upload token (mutually exclusive with drive_document_id).
        """
        return await _run(
            books.add_uploaded_book(
                drive_document_id=drive_document_id,
                name=name,
                mime_type=mime_type,
                upload_client_token=upload_client_token,
            )
        )

    @mcp.tool()
    async def update_user_settings(
        notes_export_enabled: bool | None = None,
        notes_export_folder_name: str | None = None,
        notification: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Update your Google Books account settings (Drive notes export and/or notification prefs).

        Args:
            notes_export_enabled: Enable or disable exporting Play Books notes to Google Drive.
            notes_export_folder_name: Google Drive folder name used for exported Play Books notes.
            notification: Optional notification settings object (e.g., {"priceDrop": {"opted_state": "OPTED_IN"}}).
        """
        return await _run(
            books.update_user_settings(
                notes_export_enabled=notes_export_enabled,
                notes_export_folder_name=notes_export_folder_name,
                notification=notification,
            )
        )

    @mcp.tool()
    async def list_annotations(
        volume_id: str | None = None,
        content_version: str | None = None,
        layer_id: str | None = None,
        max_results: int = 40,
        page_token: str | None = None,
        show_deleted: bool | None = None,
        updated_min: str | None = None,
        updated_max: str | None = None,
    ) -> dict[str, Any]:
        """List private annotations (notes, highlights, bookmarks) in your mylibrary.

        Args:
            volume_id: Google Books volume ID to filter by.
            content_version: Volume contentVersion (often required alongside volume_id).
            layer_id: Optional layer ID (e.g., "notes").
            max_results: Maximum annotations per page (1-40, default 40).
            page_token: Optional pagination token.
            show_deleted: Include deleted annotations if True.
            updated_min: Optional RFC 3339 lower bound on updated timestamp.
            updated_max: Optional RFC 3339 upper bound on updated timestamp.
        """
        return await _run(
            books.list_annotations(
                volume_id=volume_id,
                content_version=content_version,
                layer_id=layer_id,
                max_results=max_results,
                page_token=page_token,
                show_deleted=show_deleted,
                updated_min=updated_min,
                updated_max=updated_max,
            )
        )

    @mcp.tool()
    async def create_annotation(
        volume_id: str,
        layer_id: str = "notes",
        selected_text: str | None = None,
        data: str | None = None,
        highlight_style: str | None = None,
        client_version_ranges: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Create a new annotation (note/highlight) on a volume in mylibrary.

        Args:
            volume_id: Google Books volume ID.
            layer_id: Annotation layer ID (default "notes").
            selected_text: Optional highlighted passage text.
            data: Optional note/comment text.
            highlight_style: Optional highlight color/style identifier.
            client_version_ranges: Optional version/position range object from Google Books.
        """
        return await _run(
            books.create_annotation(
                volume_id,
                layer_id=layer_id,
                selected_text=selected_text,
                data=data,
                highlight_style=highlight_style,
                client_version_ranges=client_version_ranges,
            )
        )

    @mcp.tool()
    async def update_annotation(
        annotation_id: str,
        selected_text: str | None = None,
        data: str | None = None,
        highlight_style: str | None = None,
        deleted: bool | None = None,
    ) -> dict[str, Any]:
        """Update an existing annotation in mylibrary.

        Args:
            annotation_id: Annotation ID to update.
            selected_text: Updated highlighted text.
            data: Updated note/comment text.
            highlight_style: Updated highlight style.
            deleted: Optional deleted flag.
        """
        return await _run(
            books.update_annotation(
                annotation_id,
                selected_text=selected_text,
                data=data,
                highlight_style=highlight_style,
                deleted=deleted,
            )
        )

    @mcp.tool()
    async def delete_annotation(annotation_id: str) -> dict[str, Any]:
        """Delete an annotation from mylibrary.

        Args:
            annotation_id: Annotation ID to delete.
        """
        return await _run(books.delete_annotation(annotation_id))

    if clear_enabled:

        @mcp.tool()
        async def clear_shelf_volumes(shelf_id: str) -> dict[str, Any]:
            """DESTRUCTIVE: Remove ALL volumes from a bookshelf.

            Only available when GOOGLE_BOOKS_ALLOW_CLEAR_SHELF=true.

            Args:
                shelf_id: Bookshelf ID to clear completely.
            """
            if allow_clear_shelf is None and not is_clear_shelf_enabled():
                raise ToolError(
                    f"clear_shelf_volumes is disabled. Set {ALLOW_CLEAR_SHELF_ENV}=true to enable."
                )
            return await _run(books.clear_shelf_volumes(shelf_id))

    if delete_enabled:

        @mcp.tool()
        async def delete_uploaded_book(volume_id: str) -> dict[str, Any]:
            """DESTRUCTIVE: Permanently delete a user-uploaded book from Google Play Books.

            Only available when GOOGLE_BOOKS_ALLOW_DELETE_UPLOADED=true.

            Args:
                volume_id: Google Books volume ID of the uploaded book to delete.
            """
            if allow_delete_uploaded is None and not is_delete_uploaded_enabled():
                raise ToolError(
                    "delete_uploaded_book is disabled. "
                    f"Set {ALLOW_DELETE_UPLOADED_ENV}=true to enable."
                )
            return await _run(books.delete_uploaded_book(volume_id))

    return mcp


def main(argv: list[str] | None = None) -> int:
    """CLI entry point supporting `serve`, `auth`, and `status` subcommands."""
    parser = argparse.ArgumentParser(
        prog="google-books-mcp",
        description="MCP server for Google Books / Google Play Books mylibrary.",
    )
    subparsers = parser.add_subparsers(dest="command")

    subparsers.add_parser("serve", help="Run the MCP server over stdio (default).")

    auth_parser = subparsers.add_parser(
        "auth", help="Run interactive browser OAuth 2.0 login and save token.json."
    )
    auth_parser.add_argument(
        "--port",
        type=int,
        default=0,
        help="Local callback port for OAuth redirect (default: 0 = random free port).",
    )

    subparsers.add_parser(
        "status", help="Inspect OAuth configuration and token status without printing secrets."
    )

    args = parser.parse_args(argv)
    command = args.command or "serve"

    if command == "auth":
        try:
            saved = run_interactive_auth(port=args.port)
        except (AuthConfigError, AuthRequiredError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        print(f"Google Books OAuth token saved to: {saved}", file=sys.stderr)
        return 0

    if command == "status":
        status = get_auth_status()
        print(json.dumps(status, indent=2), file=sys.stderr)
        return 0 if status["valid"] or status["has_refresh_token"] else 1

    mcp = create_server()
    mcp.run(transport="stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
