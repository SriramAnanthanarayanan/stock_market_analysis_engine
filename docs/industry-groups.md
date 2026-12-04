# Industry group ranking

Page **Markets → Industry Groups** (`/groups`). Backend `backend/app/groups.py`, API
`backend/app/api/groups.py`, config `GroupRankConfig` (`backend/app/config.py`).

O'Neil-style traders look for leading stocks in leading groups. Before this page, sector
strength existed only inside the Confluence score (`sector_strength`, an NSE sector index
mapped from the stock's industry). This page ranks the groups of the scanned universe
directly and shows which groups lead, which ones are improving and which stocks lead them.

It is display analytics: no detector, scan, evidence row or confluence score reads it.

## Groups

Three levels, from coarse to fine:

| Level | Source | Typical count |
|---|---|---|
| Sector | NSE classification `sector`; falls back to the NIFTY 500 / F&O list `Industry` column (the same NSE sector names) | ~20 |
| Industry | NSE classification `industry` | ~60 |
| Basic industry | NSE classification `basicIndustry` (closest to O'Neil's industry groups) | ~180 |

The NSE classification (macro, sector, industry, basic industry) comes from the NSE quote API
(`/api/quote-equity?symbol=`, field `industryInfo`; older payloads: `metadata.industry` /
`info.industry` as the basic industry). It is stored in the `stock_industry` table
(migration 15):

- Fetched in the background, one request every 0.4 s, with the browser warm-up NSE needs
  (re-warmed after 401 / 403). About 6 minutes for the ~800-stock universe.
- Refetched after 120 days; failed symbols are retried after 7 days.
- A failed refetch never erases a classification found earlier (only the error is recorded).
- Stops after 8 consecutive failures (NSE blocking or offline) and says so on the page.
- Started by the **Fetch for N stocks** button, or automatically on the first visit of the
  page when more than 20 % of the universe is unclassified (only when background jobs are on;
  tests and offline runs never reach NSE).
- New classifications are ranked right away: the fetch job reports done only after the ranking
  was computed with them (a ranking that is already running, e.g. after a scan, computes once more).
- Stocks NSE does not classify, or not yet fetched, form the **Unclassified** group, which is
  listed but never ranked. Until the classification is fetched, the Industry and Basic industry
  tabs stay disabled and the sector level uses the universe list's `Industry` column.

## Ranking

Inputs: the cached completed daily candles of every universe stock (the active data source and
price basis), up to the latest completed session. Nothing is filled or guessed.

- **Group index**: equal-weighted, daily rebalanced mean of the members' daily returns, base 100
  on the first day a member traded (no flat history before a group's first listing). Returns use
  the dividend-adjusted close when the cache has it for the last year, else the close (the same
  rule as the rest of the app: `adj_close` only for returns). A member's daily move beyond
  ±40 % (`max_daily_move`) is left out of the group index as a bad print or unadjusted split
  and counted ("N prints left out" in the drill-down). A missing session carries the member's
  last close forward, so the move counts on the day trading resumes.
- **Composite** (stocks and group indices): 40 % 3-month + 20 % 6-month + 20 % 9-month + 20 %
  12-month return (IBD-style, the latest quarter weighted double). Periods are 63 / 126 / 189 /
  252 sessions.
- **Young listings**: the composite needs the 3- and 6-month returns; a stock or group index with
  less than 12 months of history is rated on the periods it has, with the weights re-normalised.
  These ratings are marked `*` (ASSUMPTION). A stock with under 6 months of history is not
  rated.
- **Rank**: groups with at least 3 members with data (`min_members`) and a composite are ranked
  by composite (1 = strongest). Smaller groups are listed, not ranked (checkbox *show unranked*).
- **RS rating** (1-99): percentile of the composite among the ranked groups (group RS) or among
  all universe stocks (stock RS).
- **Rank 1 / 4 / 13 / 26 weeks ago** and the rank change (▲ moved up): the composite of each
  group index computed only from the index up to that day (5 / 20 / 65 / 130 sessions ago).
  No look-ahead: a run one week ago produced the same ranks (`test_earlier_ranks_use_only_data_up_to_that_day`).
- **vs benchmark**: the group's return relative to NIFTY 500 (official NSE index history) over
  1 / 3 / 6 / 12 months: `(1 + group) / (1 + index) - 1`.
- **Breadth**: share of members above their 50- and 200-day averages, within 25 % of their
  52-week high (`near_high_pct`), and at a new 52-week high in the last 5 sessions.
- **Leaders**: the three members with the highest composite.

### Limitations (ASSUMPTION, not validated)

- Survivorship: groups are today's members of the universe (NIFTY 500 + F&O + recent IPOs),
  not the full NSE list and not the historical membership.
- Equal weight: a small member moves its group as much as a large one.
- The weights, the 3-member minimum, the 40 % print filter and the 25 % near-high band are
  engineering defaults (`GROUP_RANK_PARAM_META`); no accuracy is claimed.

## When it is computed

- In the background after every live 1D scan (`scanner.py`), and on a page visit when a newer
  completed session exists or the data source / price basis changed (at most every 10 minutes).
- **Recompute** runs it again from the cached candles (~1 s for the live universe).
- The result is cached in memory and in `backend/data/industry_groups.json` with the as-of date,
  provider, price basis, config version and hash.

## API

| Method | Path | |
|---|---|---|
| GET | `/api/groups?level=sector\|industry\|basic_industry` | ranked groups of one level (`ready` false while the first computation runs) |
| GET | `/api/groups/members?level=&group=` | members with returns, RS rating, distance from the high, 50 / 200-day flags (404 for an unknown group) |
| POST | `/api/groups/refresh` | recompute |
| GET | `/api/groups/classification` | classification coverage and the fetch job |
| POST | `/api/groups/classification/refresh?force=` | fetch the NSE classification (due stocks; `force` = all) |

The **Data status** page lists the classification as a dataset ("NSE industry classification").

## Configuration

`GroupRankConfig` 1.0.0 `6b8469b6ce3ec6f2` (`KNOWN_GROUP_RANK_CONFIG_HASHES`,
`GROUP_RANK_PARAM_META`): `weights`, `min_members` 3, `max_daily_move` 0.40,
`near_high_pct` 0.25, `benchmark` NIFTY 500, `history_sessions` 520,
`classification_max_age_days` 120, `classification_spacing_s` 0.4,
`composite_required` (3m, 6m).

## Verification

- `pytest tests/test_groups.py` (8 tests: ranking and breadth, equal-weight index and bad
  prints, no look-ahead of earlier ranks, small groups and benchmark, young listings, NSE quote
  parsing, the fetcher with a fake NSE session and storage, the API).
- `ONLY=groups node frontend/scripts/verify-data-tools.mjs <dir>` (13 checks on the synthetic
  demo; the demo seeds a SYNTHETIC classification for 15 of its 16 stocks).
