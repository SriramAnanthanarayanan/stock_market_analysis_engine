# Data source: Yahoo Finance or your broker via OpenAlgo

Added 2026-12-03. Code: `backend/app/providers/openalgo.py`, `backend/app/datasource.py`,
`backend/app/api/datasource.py`; UI: **Data → Data source** (`/data/source`), the header
badge and the educational-use banner (`frontend/src/components/DataSourceBanner.tsx`).

## Sources

| Source | When | Notes |
|---|---|---|
| Yahoo Finance (yfinance) | Default | Unofficial; may be delayed, incomplete or revised; personal, non-commercial use under Yahoo's terms. The app shows an **"Educational use only"** banner, a header badge and a footer notice for as long as Yahoo is the source. |
| Your broker via OpenAlgo | After you connect it | Your own OpenAlgo server (self-hosted, AGPL-3.0, <https://openalgo.in>) logged in to your broker. The app only calls OpenAlgo's REST API; no OpenAlgo code is bundled. |

## Connecting a broker

1. Install OpenAlgo, start it (default `http://127.0.0.1:5000`) and log in to your broker
   there. Broker sessions expire daily (Indian brokers' token rules): log in again each day.
2. Copy the API key from OpenAlgo → API Key.
3. In **Data source**, enter the address and the key, press **Test connection**, then
   **Use my broker data**.

The test runs `ping` (is the key valid and the broker logged in?), `intervals` (does the
broker serve daily and 1-hour candles?) and a 20-day daily `history` request for SBIN (or
the first stock of the universe); if that is empty, 180 days, and a candle older than 7
days is reported as a stale source. Switching runs the test again and refuses to switch
when it fails.

Endpoints used (POST, JSON, the API key in the body): `/api/v1/ping`, `/api/v1/intervals`,
`/api/v1/history` (`symbol`, `exchange=NSE`, `interval` `D` / `1h`, `start_date`,
`end_date`, `source` `api` = broker or `db` = OpenAlgo's Historify database). Orders are
never sent.

## How candles are downloaded from the broker

* **Daily**: interval `D`, walked backwards in date chunks (2000 days first) until two
  consecutive chunks are empty or the NSE start (1994-11-03). A chunk the broker refuses
  (HTTP 400, not a symbol error) is halved and the smaller size is remembered; the next
  chunk always ends just before the oldest candle received, so a broker that silently
  returns only the newest part of a range leaves no gap. ASSUMPTION: 2000 days (daily)
  and 365 days (hourly) are what most brokers accept in one request (Kite / Angel limits).
* **Weekly**: aggregated from the daily candles (week = Monday 09:15 IST; open first,
  high max, low min, close last, volume = sum of the known daily volumes). Not every
  broker serves weekly bars and brokers anchor them differently. A full weekly download
  reuses the cached daily candles and fetches only what is newer.
* **Hourly**: interval `1h`, 2 years on the first download (like Yahoo's cap); the cache
  keeps growing through incremental refreshes.
* **Timestamps**: epoch seconds (or ms) → IST. Daily bars are stamped 09:15 IST of their
  IST date whatever convention the broker uses (midnight UTC / IST, open time).
* **adj_close** (dividend-adjusted close) does not exist at brokers: it stays missing,
  never guessed. Return calculations fall back to raw closes, as for any cache without
  adjusted closes.
* **Rate limits**: requests are sequential with a pause (default 0.34 s, editable;
  ASSUMPTION: ~3 history requests/s, the strictest common broker limit). HTTP 429 / 5xx /
  connection errors are retried with backoff. HTTP 403 (key refused / broker logged out)
  or an unreachable server stops the whole batch at once.
* The API key is stored in the local database only (`app_settings`), never logged, never
  returned by the API (masked `********abcd`) and never part of an error message.

## Price basis and switching

Broker candles carry their own price basis, `broker_raw` ("Broker OHLC via OpenAlgo (raw
prices; split/bonus adjustment as supplied by the broker)"), and live in their own folder
`backend/cache/ohlcv_openalgo/<interval>/`. Yahoo keeps `backend/cache/ohlcv/` and
`raw_split_adjusted`. Hard rule 4 holds: the two are never mixed in one series, and
`load_current` refuses a cache on the other basis.

Switching (refused while a scan runs):

1. saves the outgoing source's `market_data` rows to `market_data_saved` and restores the
   incoming source's rows whose candle files still exist, so switching back and forth
   does not download everything again;
2. swaps the provider in place (`Services.apply_provider`): the store's folder and price
   basis follow it;
3. failures of the other source no longer put a symbol into the failed-symbol cool-down;
4. open pattern tracks of the old basis close as `data_changed` on their next scan (like
   the E1 basis change), because their geometry is not comparable;
5. the startup scan sequence runs in the background (trigger `data_source`): the
   scheduler's "price basis changed" rule rescans every timeframe, which downloads the
   new source's candles. Progress: the header strip and **Data status**.

The saved source is restored at the next start. Unchanged on purpose:

* official NSE index history (indices), index 1-hour candles (verified Yahoo tickers) and
  the split factors of recent IPOs (Yahoo split events) keep their current sources
  (`Services.yahoo_market`, `Services.yahoo_provider`);
* detectors, configs and their hashes.

ASSUMPTION: the broker's history is split / bonus adjusted like TradingView (Kite and most
brokers adjust; not verified for every broker). **Data health** flags a series that looks
unadjusted at a known split / bonus ex-date.

## Broker offline

When OpenAlgo cannot be reached or the broker session expired, the header badge turns red
("· offline") and a red banner explains what to do. Charts keep the candles already
downloaded; no Yahoo candle is mixed in. Log in to the broker in OpenAlgo, or switch back
to Yahoo (its saved candles are reused).

## Tests

`backend/tests/test_openalgo.py` (offline, in-process fake server `app/fake_openalgo.py`,
plus one real-HTTP check against the fake on 127.0.0.1): timestamp conventions, weekly
aggregation, host validation, key masking, retries, throttling, chunk walking (refused
ranges halved, truncated answers, unknown symbols, auth failures), incremental + hourly,
weekly from cached daily candles, the API (key never returned), switching both ways
(own folder, Yahoo files untouched, saved rows restored, tracker basis) and the restart.

UI: `frontend/scripts/verify-data-tools.mjs` (`ONLY=source`); with `OA_KEY` it switches to
the broker, scans and switches back. On the synthetic demo:
`python scripts/synthetic_demo.py --port 8031 --data-dir <dir> --fake-openalgo-port 5000`
(SYNTHETIC fake OpenAlgo, key `demo-openalgo-key-0001`).
