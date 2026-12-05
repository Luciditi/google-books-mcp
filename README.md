# google-books-mcp

Local Model Context Protocol (MCP) server for the **Google Books API v1** with OAuth 2.0 support for your personal Google Play Books `mylibrary` (reading shelves, shelf volumes, book metadata, and catalog search).

## Features

### Auth Tools
* `auth_start` — Start an in-session browser OAuth 2.0 flow from your MCP client. Opens Google's consent screen, listens on a temporary `127.0.0.1` loopback callback, and saves `token.json` automatically once approved.
* `auth_status` — Check OAuth env configuration, `token.json` validity/expiry, and pending browser sign-in status.

### Read Tools
* `list_bookshelves` — List your private and public bookshelves (`0` Favorites, `1` Purchased, `2` To Read, `3` Reading Now, `4` Have Read, `5` Reviewed, `6` Recently Viewed, `7` My Google eBooks, `8` Books for You, `9` Browsing History, plus legacy custom shelves).
* `get_bookshelf` — Get metadata for a single bookshelf by ID.
* `list_shelf_volumes` — List books on a bookshelf with pagination and `userInfo` (purchase/upload flags, timestamps, review).
* `list_user_bookshelves` / `get_user_bookshelf` / `list_user_shelf_volumes` — Browse public bookshelves of another Google Books user by `user_id`.
* `list_uploaded_books` — List user-uploaded EPUB/PDF files (`volumes/useruploaded`).
* `get_volume` — Fetch full volume metadata plus authenticated `userInfo`, `accessInfo`, and `seriesInfo`.
* `get_associated_volumes` — Fetch books related to a given volume (`end-of-sample`, `end-of-volume`, `related-for-play`).
* `get_series` / `get_series_membership` — Fetch book series metadata and list volumes belonging to a series.
* `search_books` — Search the Google Books catalog (`intitle:`, `inauthor:`, `isbn:`, `subject:`, filters, `lang_restrict`, `print_type`, `download`, sorting).
* `search_my_library` — Auto-paginate and filter across a personal shelf by text query, purchased/uploaded status, or acquisition year in one call.
* `list_annotations` — List private annotations (notes, highlights, bookmarks) in `mylibrary`.
* `get_user_settings` — Check Google Books settings (including whether Drive notes export is enabled).
* `get_family_info` — Check Google Play Family Library membership details.
* `get_reading_position` — Query the `/mylibrary/readingpositions/{volumeId}` endpoint *(see quirks below)*.

### Write Tools
* `add_volume_to_shelf` — Add a volume to a bookshelf.
* `remove_volume_from_shelf` — Remove a volume from a bookshelf.
* `move_volume_in_shelf` — Reorder a volume within a bookshelf.
* `add_uploaded_book` — Import an EPUB/PDF into Google Play Books from Google Drive (`drive_document_id`) or an upload token.
* `update_uploaded_book` — Update title and/or author metadata on an uploaded EPUB/PDF.
* `create_annotation` / `update_annotation` / `delete_annotation` — Create, update, or delete annotations in `mylibrary`.
* `update_user_settings` — Enable/disable Drive notes export, change the export folder name, or update notification prefs.
* `share_with_family` / `unshare_with_family` — Share or unshare an eligible volume with your Google Family Library.
* `set_reading_position` — Update reading position for a volume *(see quirks below)*.
* `clear_shelf_volumes` *(gated)* — Clear all volumes from a bookshelf. **Disabled by default**; only exposed and permitted when `GOOGLE_BOOKS_ALLOW_CLEAR_SHELF=true`.
* `delete_uploaded_book` *(gated)* — Permanently delete a user-uploaded book. **Disabled by default**; only exposed and permitted when `GOOGLE_BOOKS_ALLOW_DELETE_UPLOADED=true`.

## Prerequisites

* Python 3.11+ and [`uv`](https://docs.astral.sh/uv/)
* A Google Cloud project with the **Books API** enabled and a Desktop OAuth 2.0 client

## One-Time Google Cloud Setup

1. Open the [Google Cloud Console](https://console.cloud.google.com/) and select or create a project.
2. Go to **APIs & Services -> Library**, search for **Books API**, and click **Enable**.
3. Go to **APIs & Services -> Credentials -> Create Credentials -> OAuth client ID**:
   * Application type: **Desktop app**
   * Name: e.g. `Google Books MCP`
4. Under **OAuth consent screen -> Data Access / Scopes**, ensure `https://www.googleapis.com/auth/books` is allowed. If the app is in **Testing** mode, add your Google account under **Test users** *(note: Testing-mode refresh tokens expire after 7 days)*.
5. Save the generated **Client ID** and **Client Secret** for your environment variables (`GOOGLE_OAUTH_CLIENT_ID` and `GOOGLE_OAUTH_CLIENT_SECRET`).

## Installation & MCP Client Configuration

Install dependencies locally with `uv`:

```bash
git clone <repo-url> google-books-mcp
cd google-books-mcp
uv sync
```

Add the server to your MCP client configuration (stdio transport):

```json
{
  "mcpServers": {
    "google-books": {
      "command": "uv",
      "args": [
        "run",
        "--frozen",
        "--directory",
        "/path/to/google-books-mcp",
        "google-books-mcp",
        "serve"
      ],
      "env": {
        "GOOGLE_OAUTH_CLIENT_ID": "<your-client-id>",
        "GOOGLE_OAUTH_CLIENT_SECRET": "<your-client-secret>",
        "GOOGLE_BOOKS_ALLOW_CLEAR_SHELF": "false",
        "GOOGLE_BOOKS_ALLOW_DELETE_UPLOADED": "false"
      }
    }
  }
}
```

Optionally set `GOOGLE_BOOKS_CREDENTIALS_DIR` in `env` to customize where `token.json` is stored (defaults to `$XDG_CONFIG_HOME/google-books-mcp`, or `~/.config/google-books-mcp`).

## Authorize & Check Status

### Option A: Inside Your MCP Client (Recommended)
After loading the `google-books` MCP server in your client, ask your assistant to call `auth_start`. Your browser opens to Google's consent screen and `token.json` is saved automatically with `0600` permissions once you approve. You can check status anytime via `auth_status`.

### Option B: CLI (Terminal)
Run the one-time interactive browser OAuth flow from a terminal:

```bash
GOOGLE_OAUTH_CLIENT_ID="<your-client-id>" \
GOOGLE_OAUTH_CLIENT_SECRET="<your-client-secret>" \
uv run --frozen --directory /path/to/google-books-mcp google-books-mcp auth
```

Verify your stored token status without printing secrets:

```bash
GOOGLE_OAUTH_CLIENT_ID="<your-client-id>" \
GOOGLE_OAUTH_CLIENT_SECRET="<your-client-secret>" \
uv run --frozen --directory /path/to/google-books-mcp google-books-mcp status
```

## Environment Variables

| Variable | Required | Default | Description |
| :--- | :--- | :--- | :--- |
| `GOOGLE_OAUTH_CLIENT_ID` | Yes | — | Google OAuth Desktop Client ID |
| `GOOGLE_OAUTH_CLIENT_SECRET` | Yes | — | Google OAuth Desktop Client Secret |
| `GOOGLE_BOOKS_CREDENTIALS_DIR` | No | `$XDG_CONFIG_HOME/google-books-mcp` or `~/.config/google-books-mcp` | Directory storing `token.json` (`0600`) |
| `GOOGLE_BOOKS_ALLOW_CLEAR_SHELF` | No | `false` | Set to `true` to expose and allow `clear_shelf_volumes` |
| `GOOGLE_BOOKS_ALLOW_DELETE_UPLOADED` | No | `false` | Set to `true` to expose and allow `delete_uploaded_book` |

## Known Google Books API Quirks

* **Stale `volumeCount` on `list_bookshelves`:** Google often reports stale or zero counts for shelf `1` (**Purchased**) and shelf `7` (**My Google eBooks**) in `list_bookshelves`, even when `list_shelf_volumes` returns your full library. Always call `list_shelf_volumes` directly on shelves `1` (Play Store purchases) and `7` (all purchases + uploaded EPUBs/PDFs).
* **Play Books app custom shelves:** Custom "Shelves" created in the modern Google Play Books app (Android/iOS/`play.google.com/books`) are not exposed through the legacy Google Books v1 `mylibrary/bookshelves` API. Only legacy `books.google.com` custom bookshelves (`1001+`) appear in `list_bookshelves`.
* **Shelf `9` (Browsing history):** Appears in `list_bookshelves` metadata, but calling `list_shelf_volumes(shelf_id="9")` returns `HTTP 404 (notFound)`.
* **Reading positions (`get_reading_position` / `set_reading_position`):** Google currently returns `HTTP 501 (notImplemented)` on `/mylibrary/readingpositions/{volumeId}` for consumer accounts, and omits `readingPosition` from volume responses.
* **Pagination & delisted titles on legacy shelves:** Some legacy shelves (such as `4` **Have read**) cap page size at 20 items and may report a slightly higher `totalItems` than unique returned volumes when older catalog entries have been delisted.
* **Shared GCP project OAuth scopes:** `auth_start` intentionally omits `include_granted_scopes=true` so Google requests only `https://www.googleapis.com/auth/books` instead of merging previously granted incompatible scopes (e.g. `drive.file` + YouTube scopes) from the same GCP project.

## Development & Tests

```bash
uv sync
uv run pytest -v
```
