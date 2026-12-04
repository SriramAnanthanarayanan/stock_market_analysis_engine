# Corporate actions on charts

Splits, bonus issues, dividends, rights issues, demergers and buybacks, drawn as markers on the
bar of their ex-date. They explain sudden gaps in a chart.

- **Chart markers** appear on every stock chart (chart page and preview drawer).
  - Layers menu: **Corporate actions** is on by default; **Dividends** is off by default.
  - Chart terminal bar: **Corp. actions** and **Dividends** switches.
- **Preview line** "Corporate actions": the latest split / bonus / other action, the latest
  dividend and the next announced action.
- **Data status** dataset "Corporate actions (NSE)" (key `corp_actions`).
- **Data health check** "Split / bonus issue looks unadjusted" (`docs/data-status.md`) uses the
  stored split and bonus factors.
- Code:
  - backend `backend/app/corpactions.py` and `backend/app/api/corpactions.py`;
  - tables `corporate_actions` and `corporate_action_fetches` (migration 17);
  - frontend `src/charts/corpMarkers.ts` and `src/api/corpactions.ts`.

Corporate actions are only displayed. No detector, scan, evidence row or confluence score reads
them, and they never change candles.

## Why gaps appear

What a corporate action does to the chart depends on the price basis:

| Price basis | Split / bonus | Dividend |
|---|---|---|
| Yahoo, the default (raw OHLC, split / bonus adjusted, `auto_adjust=False`) | no gap | gap on the ex-date (the price falls by about the dividend) |
| Broker data through OpenAlgo | a crash of the split factor **unless the broker adjusts its history** | gap |

- Demergers and rights issues are not adjusted on either basis.
- A gap at a marked ex-date is therefore expected.
- An unadjusted split is reported by the data health check. The check needs daily candles: it
  compares the close before the ex-date with the open on it.

## Source: NSE corporate actions

The list comes from `https://www.nseindia.com/api/corporates-corporateActions?index=equities&from_date=01-01-YYYY&to_date=31-12-YYYY`.
It is public and free.

- One request per calendar year returns every listed company's actions. The request uses the
  same browser warm-up as the other NSE APIs.
- Rows are kept for series EQ, BE and BZ, and for rows without a series. SME series are left out.
- A row without an ex-date is skipped. A row NSE lists twice is stored once.

NSE's `subject` text is parsed into actions. The original text is stored with each action.

| NSE subject (examples) | Kind | Label | Factor |
|---|---|---|---|
| `Bonus 1:1`, `Bonus 3:2` | bonus | `Bonus 1:1` | (a + b) / b: 2, 2.5 |
| `Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share` | split | `Split FV 10→2` | 10 / 2 = 5 |
| `Consolidation Of Shares From Rs 1/- ... To Rs 10/-` | consolidation | `Consolidation FV 1→10` | 0.1 |
| `Dividend - Rs 2 Per Share`, `Interim Dividend - Rs 5 ... And Special Dividend - Rs 10 ...` | dividend | `Div ₹2`, `Div ₹15` (amounts of one subject added) | |
| `Dividend - 40%` | dividend | `Div 40%` (percent of face value; no amount) | |
| `Rights 1:4 @ Premium Rs 90/-` | rights | `Rights 1:4` | |
| `Demerger`, `Scheme of Arrangement` | demerger | `Demerger` | |
| `Buy Back` | buyback | `Buyback` | |
| `Annual General Meeting`, `Interest Payment`, other subjects | ignored | | |

ASSUMPTION: the parser covers NSE's usual wording; it is not a complete grammar.
- A subject in other words is ignored and gets no marker.
- A bonus or split whose numbers cannot be read is stored without a factor. It still gets its
  marker, but the split check skips it.

## Download

The update runs at three points:

- **At startup**, after the delivery update.
- **Every day with the universe refresh.** It fetches the current and the previous year again,
  so new announcements arrive and withdrawn ones disappear: a re-fetched year replaces that
  year's stored NSE rows.
- **On demand** with `POST /api/corporate-actions/refresh`.
  - `?force=true` fetches every year again.
  - Without it, a stored year older than the previous year is not fetched again.

How far back it goes:

- Years are fetched from the current year back to 2000, with 1 s between requests.
- Two empty years in a row end the history.
- Two failed years in a row stop the update with the reason, for example "HTTP 403", "not JSON"
  or a blocked network. Years stored earlier are kept.

### Yahoo fallback

The Yahoo fallback applies only while no NSE year could be fetched (NSE blocked, offline, or a
first start without network).

- Opening a stock's chart loads that stock's Yahoo split and dividend history.
- The history is cached for 30 days (1 day after an error).
- Yahoo reports bonus issues as splits (`Split 2:1 (Yahoo)`), and its dividend amounts are
  adjusted for later splits.
- The preview line marks such data "(Yahoo; NSE list not fetched yet)".

How the two sources are merged:

- NSE rows are always shown.
- A Yahoo event is dropped when NSE has an action of the same class (share count or dividend)
  within 3 days of it.

## Markers

| Kind | Marker |
|---|---|
| split / bonus / consolidation | yellow square above the bar |
| rights / demerger / buyback | purple square above the bar |
| dividend (Dividends layer) | green circle below the bar |

Where a marker goes depends on the timeframe:

- **1H / 4H / 1D:** on the first bar of the ex-date session. If the chart has no candle that
  session, there is no marker; it is never moved to another day.
- **1W and longer:** on the bar that contains the ex-date. During the running (incomplete) period
  the marker goes on that period's bar.
- An ex-date after today is not drawn; the preview lists it as `next:`.
- **Text labels** off removes the marker text; the squares and circles stay.
- **Hide all (H)** hides both layers.
- Index charts have no corporate actions: both layers are greyed out in the Layers menu.

## Limitations

- **Ex-date only.** The record date is stored but not drawn. Since T+1 settlement (2023) the two
  are the same day. Before that, the ex-date was usually one or two sessions before the record
  date.
- **NSE coverage.** The list covers what NSE publishes for its listed companies. Actions from
  before a company's NSE listing are not in it.
- **Dividend size.** A dividend's gap is small next to the day's range, so the layer is opt-in.

## API

| Method | Path | |
|---|---|---|
| GET | `/api/corporate-actions?symbol=` | `actions` (ex-date today or earlier, oldest first), `upcoming` (announced), `sources`, `nse_years` |
| GET | `/api/corporate-actions/status` | NSE / Yahoo action counts, years stored, last fetch, last errors, update job |
| POST | `/api/corporate-actions/refresh?force=` | fetch the NSE list again (current and previous year; `force`: every year) |

## Verification

- `pytest tests/test_corpactions.py` (21 tests) covers:
  - subject parsing (16 cases);
  - normalising NSE rows;
  - the fetcher's warm-up and the re-warm after 403;
  - the year-by-year update: recent years refreshed, the empty-history stop, the failure stop,
    the replacement of withdrawn actions;
  - the Yahoo fallback (only without NSE, cached) and the merge;
  - the API (past and announced actions) and the Data status row;
  - the split factors the health check receives.
- `npm test` (`tests/corp.test.mjs`) covers:
  - ex-date to bar time;
  - no marker on a missing session;
  - hourly and weekly placement;
  - the preview summary.
- `ONLY=corp node frontend/scripts/verify-data-tools.mjs <dir>` runs 10 checks on the synthetic
  demo, which seeds 9 SYNTHETIC NSE-format actions for RWALK, FCHAN and BREAK52, including one
  announced action:
  - markers on 1D and 1W;
  - the Dividends and Corp. actions switches;
  - the preview line and the Layers menu;
  - the Data status row.
