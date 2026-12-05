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


def is_clear_shelf_enabled() -> bool:
    """Return True only if GOOGLE_BOOKS_ALLOW_CLEAR_SHELF is set to a truthy value."""
    raw = os.environ.get(ALLOW_CLEAR_SHELF_ENV, "false").strip().lower()
    return raw in {"1", "true", "yes"}


def create_server(
    client: GoogleBooksClient | None = None,
    *,
    allow_clear_shelf: bool | None = None,
    auth_manager: BackgroundOAuthManager | None = None,
) -> MCPServer:
    """Create and configure the Google Books MCPServer instance."""
    books = client or GoogleBooksClient()
    manager = auth_manager or BackgroundOAuthManager()
    clear_enabled = (
        is_clear_shelf_enabled() if allow_clear_shelf is None else allow_clear_shelf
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
    ) -> dict[str, Any]:
        """Search the Google Books catalog.

        Args:
            query: Search query (supports qualifiers like intitle:, inauthor:, isbn:, subject:).
            max_results: Maximum results to return (1-40, default 10).
            start_index: Zero-based pagination offset (default 0).
            filter: Optional filter: partial, full, free-ebooks, paid-ebooks, or ebooks.
            order_by: Optional sort order: relevance or newest.
        """
        return await _run(
            books.search_books(
                query,
                max_results=max_results,
                start_index=start_index,
                filter=filter,
                order_by=order_by,
            )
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
