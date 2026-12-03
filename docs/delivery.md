# Delivery % for every stock

Page **Markets → Delivery %** (`/delivery`), a **Delivery % pane** on 1D / 1W stock charts
(Layers menu), and the **Data status** dataset "NSE delivery % (equity bhavcopy)".
Backend `backend/app/delivery.py`, API `backend/app/api/delivery.py`, tables
`stock_delivery` / `delivery_sessions` (migration 16).

Indian traders read the delivery percentage to judge buying quality: shares taken into
delivery (held overnight) rather than bought and sold within the day. Before this feature the
app showed it only for F&O stocks (context columns of the F&O OI Buildup page).

It is display analytics: no detector, scan, evidence row or confluence score reads it.

## Source

NSE full equity bhavcopy `sec_bhavdata_full_DDMMYYYY.csv` from nsearchives.nseindia.com
(public, free, published after the close, usually in the evening):

| Column | Stored as |
|---|---|
| `SYMBOL`, `SERIES` | `symbol`, `series` |
| `TTL_TRD_QNTY` | `volume` (traded quantity) |
| `DELIV_QTY` | `deliv_qty` (deliverable quantity) |
| `DELIV_PER` | `deliv_per` (as published by NSE) |
| `CLOSE_PRICE` | `close` (NSE close, for the day's change on the page) |

- Every EQ, BE and BZ row is stored (about 2,300 stocks a session), not only the scanned
  universe, so a stock that joins the universe later (a new IPO) already has its history.
  SME series (SM / ST) are left out.
- BE / BZ are trade-for-trade series: every trade must be delivered, so their delivery % is
  100 by rule. They are flagged **T2T**, hidden by default on the page and drawn grey in the
  chart pane.
- `-` in the delivery columns stays missing, never 0 (nothing manufactured).
- A symbol listed in two series the same day keeps its EQ row.
- A file whose `DATE1` is not the requested session is refused and recorded as an error
  (never stored under the wrong date).

## Download

- The file is the one the F&O OI feature already downloads. Raw files are shared in
  `backend/cache/bhavcopy/eq/` (deleted after 45 days, like the F&O files; every value is in the
  database by then).
- The F&O ingest stores the delivery rows of the file it has just loaded (no second download).
- The delivery update stores every session of the last `PAS_DELIVERY_BACKFILL_SESSIONS`
  (default 260, about one year) that is not stored yet: from the shared cache first, then from
  NSE (one request every 0.3 s; about 2 minutes for a year on a normal connection). It waits for
  a running F&O update first, so files that update downloads are read from the cache.
- It runs at startup (after the F&O catch-up) and with the evening F&O job (weekdays 18:05 to
  23:35 IST, every 30 minutes until the latest session is stored). **Update** on the page runs it
  on demand.
- A session NSE has no file for (holiday, not published) is marked missing; the last 5 days are
  retried. Three sessions in a row that fail to download stop the update with
  "NSE archives unreachable".

## Page

The latest stored session (never later than the latest completed session) for the chosen
universe (All / NIFTY 500 / F&O / Recent IPOs):

| Column | Meaning |
|---|---|
| Delivery % | NSE `DELIV_PER` of the session |
| Avg ND | mean delivery % of the previous N sessions (10 / 20 / 50; the session itself excluded) |
| Δ pts | delivery % minus that average (percentage points) |
| 5D % | sum(deliverable) / sum(traded) of the last 5 sessions |
| × avg qty | deliverable quantity / its average over the previous N sessions |
| × avg vol | traded quantity / its average over the previous N sessions |

Filter presets (ASSUMPTION: common screen settings, not validated; every threshold is
editable on the page): high delivery ≥ 60 %, delivery spike ≥ 2× the average deliverable
quantity, delivery ≥ 10 points above its average, up day + spike. Averages need at least half
of the N sessions.

Clicking a symbol opens the chart preview with the delivery pane switched on for that chart.

## Chart pane

- **1D**: the session's delivery %; bright when above the mean of the previous 20 sessions,
  dim otherwise, grey for trade-for-trade rows.
- **1W**: sum(deliverable) / sum(traded) of the week's sessions that have both, on the weekly
  candle's Monday 09:15 IST label; grey while the week is not over.
- Only bars the chart has are drawn (a session NSE lists but the price source lacks would open
  a gap). Other timeframes, indices and stocks without stored data show the layer greyed out in
  the Layers menu.

## Limitations

- Quantities across a split / bonus compare different share bases: the quantity ratios are
  distorted around that date (the percentage is not).
- History depth is what has been downloaded (one year by default); older charts have no pane.

## API

| Method | Path | |
|---|---|---|
| GET | `/api/delivery/status` | stored sessions, first / last, sessions not stored yet, the update job |
| POST | `/api/delivery/refresh?sessions=` | store missing sessions (cache first, then NSE) |
| GET | `/api/delivery/series?symbol=&timeframe=1d\|1w&avg_sessions=` | the chart pane's points (`t` = bar start, Unix seconds) |
| GET | `/api/delivery/screen?universe=&avg_sessions=` | the page's table for the latest stored session |

## Verification

- `pytest tests/test_delivery.py` (5 tests: parsing (series, missing values, wrong-date file),
  the F&O ingest storing every stock without a second download, the backfill (cache, download,
  missing), daily / weekly series and the screen (no look-ahead), the API and the Data status
  row). The F&O parity tests stay green.
- `ONLY=delivery node frontend/scripts/verify-data-tools.mjs <dir>` (12 checks on the synthetic
  demo, which seeds 120 SYNTHETIC equity bhavcopies).
