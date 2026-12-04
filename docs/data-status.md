# Data status, data health and debug logs

Added 2026-12-03. Code: `backend/app/datastatus.py`, `backend/app/api/data.py`,
`backend/app/data/store.py` (download progress); UI: **Data → Data status** (`/data`,
`frontend/src/pages/DataStatus.tsx`) and the **Download details →** link on the header strip
that shows running scans.

The header strip only says that *something* is downloading. This page answers the questions
behind it: is the download finished, which stocks are missing or failed, how many years of
history does each stock have, and does the data look sane.

## Overview tab

One card per interval of the **active data source** (Yahoo or the broker, see
`docs/data-source.md`): daily, weekly, hourly.

| Field | Meaning |
|---|---|
| Status line | `Download complete and up to date`, `Download complete; N stocks wait for the newest candle`, `N of M stocks not downloaded yet`, or `Downloading (full / incremental): done of total` while a download runs (live progress from `MarketDataService.progress`). |
| Downloaded | Share of universe stocks (`all` = NIFTY 500 + F&O + recent IPOs) with a candle file of this source and interval. |
| Up to date | Share holding the latest *completed* candle (NSE calendar: today's daily candle counts after the close + settle time; the weekly candle of the last completed week; the last completed hourly bar). |
| Chips | Up to date / Stale / Not downloaded / Failed / Other source. Click a chip to list those stocks (Stocks tab). *Other source*: the stock is cached only for the other data source (after a switch, before the rescan downloaded it). |
| Years of history | Median and maximum years between the first and the last cached candle, the oldest and newest candle, and a histogram of stocks by years of history (< 1, 1-3, 3-5, 5-10, 10-20, 20+). |

**Other data sets**: NSE index history (official), the NIFTY 500 / F&O / recent-IPO lists,
the NSE holiday calendar (the bundled `nse_holidays.json` counts until the first online
refresh; flagged when the current year is not covered) and the NSE bhavcopy store (F&O
sessions), the NSE industry classification (industry groups, `docs/industry-groups.md`) and the
NSE delivery % store (`docs/delivery.md`) and the NSE corporate-action list
(`docs/corporate-actions.md`).

Cheap: the overview reads metadata (`market_data`) and checks that candle files exist; it never
opens a candle file. While a scan or download runs it refreshes every 3 s, otherwise every 30 s.

## Stocks tab

Every universe stock with its state, first / last candle, years, number of candles, last
download and the error or note (e.g. `no data at ...` from the failed-symbol cool-down).
Filter by interval and state, search by symbol or company. Up-to-date and stale rows open the
chart preview (Space / Shift+Space step through the list).

## Health tab

**Run health check** reads every cached candle file of one interval in a background job
(`HealthChecker`, progress shown on the button) and stores the result in
`backend/data/data_health_<interval>.json`, so it survives restarts.

| Check | Severity | Rule |
|---|---|---|
| Duplicate candle timestamps | error | the same bar start twice |
| Candles out of time order | error | timestamps not increasing |
| Impossible OHLC | error | high below open/close, low above open/close, or a price <= 0 |
| Latest completed candle missing | warning | the last candle is older than the latest completed bar |
| Split / bonus issue looks unadjusted | warning | daily only: at a known split / bonus ex-date the price falls by the split factor (±15 %) - the provider did not adjust the history. Needs the corporate-action list (`docs/corporate-actions.md`). |
| Overnight move above 40 % | warning | open vs previous close, daily and weekly. ASSUMPTION: 40 % (NSE circuit limits are 20 % for most stocks; a bigger jump is usually a split / bonus or a relisting). Can be a real move: check the chart. |
| NSE sessions without a candle | info | daily, only in years the holiday calendar covers |
| Many recent candles with zero / missing volume | info | more than 20 % of the last 250 daily candles (ASSUMPTION) |
| Flat zero-volume prints | info | open = high = low = close with no volume |
| Short history | info | fewer than 60 daily candles (recent listing?) |

The checks are **diagnostics only**: nothing is changed, filled or removed (hard rule 6). Click
a check card to filter the findings; a finding opens the chart preview with markers on the
flagged dates.

## Logs tab and the debug bundle

**Download debug bundle (.zip)** (`GET /api/data/logs/export`) - attach it when reporting a
problem:

| File | Content |
|---|---|
| `README.txt` | what is inside |
| `health.json` | `/api/health` (app, database, scheduler, data source) |
| `data_status.json` | the overview above |
| `data_health_<iv>.json` | the last health check per interval, if run |
| `download_errors.csv` | the last 5000 download errors |
| `market_data.csv` | cache metadata, one row per stock and interval |
| `scans.csv` | the last 300 scans |
| `recent-log.txt` | the last 3000 log lines of this backend process (in memory) |
| `logs/*.log` | tails (5 MB each) of the log files `start.bat` / `start.ps1` write (`logs/`, or `PAS_LOG_DIR`) |

Never included: the OpenAlgo API key (it is not exported, and any accidental occurrence in a
log line is replaced by `<redacted>`), drawings, watchlists, notes and labels. Local folder
paths are shortened to `<cache>`, `<data>`, `<db>`, `<ssl>`, `<logs>`, `<app>`, `<home>` in
every spelling (as is, with forward slashes and JSON-escaped Windows backslashes).

The tab also lists the recorded download errors, grouped by message.

## API

| Endpoint | |
|---|---|
| `GET /api/data/status` | coverage per interval + other data sets + running scans |
| `GET /api/data/symbols?interval=1d&state=error,missing&q=` | per-stock cache state |
| `GET /api/data/errors?limit=200` | recent download errors, grouped |
| `GET /api/data/health?interval=1d` | health job state + last result |
| `POST /api/data/health/run?interval=1d` | start the health check (background) |
| `GET /api/data/logs/export` | the debug bundle (zip) |

## Tests

`backend/tests/test_data_status.py` (offline): state counts per interval, the symbol filter,
every health check on synthetic series (input never modified), the background job + JSON,
the bundle (no API key, short paths) and redaction of Windows / JSON-escaped paths.
UI: `frontend/scripts/verify-data-tools.mjs` (`ONLY=status`): cards, state chips → Stocks
tab, search, health run, finding → chart preview, bundle download.
