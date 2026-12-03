# Watchlist

Added 2026-12-03. Code: `backend/app/watchlist.py`, `backend/app/api/watchlist.py`,
migration 14 (`watchlist_categories`, `watchlist_items`, `watchlist_notes`); UI:
**My work → Watchlist** (`/watchlist`, `frontend/src/pages/Watchlist.tsx`) and the
**☆ Watchlist** button of the chart preview and the chart page
(`frontend/src/components/WatchlistButton.tsx`, shortcut **W**).

The purpose: while reviewing charts, park a stock with a note ("VCP 3T, pivot 1,240, wait
for volume") and come back later to check the idea on the chart. Not a recommendation list:
it holds the user's own notes.

## Adding from any chart

Every scanner opens the shared chart preview. Press **W** (or click **☆ Watchlist**):

* tick one or more categories (a stock can be in several categories, e.g. "VCP setups" and
  "Breakouts to check"); unticking asks before it removes the item and its journal;
* **New category** creates one and adds the stock to it;
* **Why?** - the setup in one line, stored with new entries;
* **Note** - written into the item's journal (if the stock is in no category yet, it is
  added to the first category with the note);
* the status of each entry can be changed in place; **Esc** closes only the panel.

Space / Shift+Space keep stepping through the scanner list; the button shows each stock's
own state (☆ not in the watchlist, ★ category name).

## The Watchlist page

* **Categories** (left): All, then the user's categories with counts; rename and colour (✎),
  reorder (↑ ↓), delete (✕). A category that still holds stocks is deleted only by moving
  its stocks to another category; a stock that is already in the target category blocks
  the move (nothing is merged or dropped silently).
* **Filters**: status (Watching, Ready (near entry), In trade, Closed, Dropped), **Review
  due** (review date today or earlier), search by symbol, company or setup.
* **Table**: symbol + company (opens the chart preview with the entry / stop / target lines
  and an "Added" marker; Space steps through the list), category, status, added date,
  added-at price, last close, change since added, levels, distance to the stop, R:R, review
  date, the bullish confluence score of the latest stored 1D snapshot, last note.
* **Detail** (click a row): status chips, category, setup, trade levels (entry / stop /
  target, optional) with R:R and distances, review date, and the **journal**.

### Journal

Every entry stores the last completed daily close at the time it was written:

| Kind | Written when |
|---|---|
| Added | the stock is added ("Added to VCP from vcp at 95.57 (close 2026-10-30) - setup") |
| Note | the user writes a note (editable, deletable) |
| Status | the status changes ("Watching → In trade") |
| Levels | entry / stop / target change |
| Moved | the item moves to another category (also when its category is deleted) |

Automatic entries cannot be edited, so the record of what happened stays intact.

### Prices

* **Added at**: the last completed daily close of the active data source when the stock was
  added (as seen then).
* **Since added**: last close / the close of that same day *in the current series* - 1. A
  split / bonus adjusted later (all older prices divided) or a switch of data source does
  not show as a loss. When that day is no longer in the series and the stored price is on
  another price basis, the change is not shown (hard rule 4: bases are never mixed).
* Completed candles only; indices use the official NSE index history.
* **R:R** = |target - entry| / |entry - stop| when the three levels are consistent (long or
  short).

## Per user, backup, import

* Per user like drawings: the `X-PAS-User` header (default `local`).
* **Export CSV**: one row per item (for a spreadsheet).
* **Backup (JSON)**: categories, items and the full journal. **Import…** merges a backup:
  categories by name, items by (category, instrument, symbol), journal entries by (time,
  kind, text). An item that was changed here after the backup was taken keeps the newer
  copy; nothing is deleted.
* User data (like drawings, hard rule 11): only the user's delete action removes rows;
  migrations never drop them. The debug bundle never contains the watchlist.

## API

| Endpoint | |
|---|---|
| `GET /api/watchlist` | categories (with counts) + items (prices, change, levels, last note, confluence) |
| `GET /api/watchlist/symbol?symbol=&instrument=` | the categories holding one symbol |
| `POST /api/watchlist/categories` · `PATCH /api/watchlist/categories/{id}` · `PUT /api/watchlist/categories/order` · `DELETE /api/watchlist/categories/{id}?move_to=` | categories |
| `POST /api/watchlist/items` | add (`category_id`, or `category_name` found / created, or the first category); adding again returns the existing item (`created: false`) and keeps the note |
| `PATCH /api/watchlist/items/{id}` | `version` required (409 when another window changed it); category, status, reason, levels (null clears), review date |
| `DELETE /api/watchlist/items/{id}` | the item and its journal |
| `GET / POST /api/watchlist/items/{id}/notes`, `PATCH / DELETE /api/watchlist/notes/{id}` | journal |
| `GET /api/watchlist/export?format=json|csv`, `POST /api/watchlist/import` | backup / import |

## Tests

`backend/tests/test_watchlist.py` (offline): default category and price capture, re-adding,
unknown symbols, one stock in two categories, refused moves and deletes, category order and
rename, versions, status / levels / review journal, null clears a level, note edit rules,
user separation, "since added" across a split adjustment and a basis change, export / import
(merge, never overwrite newer, CSV).
UI: `frontend/scripts/verify-data-tools.mjs` (`ONLY=watchlist`; uses its own test user and
removes what it created): W panel, new category, note, Space to the next stock, status,
page, journal, levels, note edit, chart with levels, move, category delete with move,
filter, CSV, remove.
