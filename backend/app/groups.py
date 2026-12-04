"""Industry group ranking (docs/industry-groups.md).

O'Neil-style traders look for leaders in leading groups. This module ranks the groups of
the stock universe (NIFTY 500 + F&O + recent IPOs):

* **Groups** - three levels: *sector* (the NIFTY 500 list's "Industry" column, ~20 groups,
  always available) and NSE's finer *industry* (~60) and *basic industry* (~180) from the
  NSE quote API (``industryInfo``; fetched in the background, kept in ``stock_industry``).
* **Group index** - equal-weighted, rebalanced daily: the group's daily return is the mean
  of its members' daily returns (dividend-adjusted close where the cache has it, else the
  close; a member's return over a suspension gap counts on the day it trades again; a daily
  move beyond ``max_daily_move`` is left out as a bad print). Completed candles only.
* **Rank** - by an IBD-style composite of 3/6/9/12-month group-index returns. The ranks 1,
  4, 13 and 26 weeks ago use the group index up to that day only (no look-ahead).
* **Breadth** - share of members above their 50- / 200-day average, near the 52-week high
  and with a new 52-week high this week (raw OHLC).
* **Stocks** - the same composite per stock and an RS rating 1-99 (percentile across the
  universe, 99 = strongest) for the member lists.

Display analytics only: nothing here is a detector, nothing feeds a scan or the confluence
score (hard rule 10). Survivorship: groups are today's members (ASSUMPTION, documented).
"""

from __future__ import annotations

import json
import logging
import math
import threading
import time
from dataclasses import asdict
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Callable
from urllib.parse import quote

import numpy as np
import pandas as pd
import requests
from sqlalchemy import select

from . import database as db
from .config import GroupRankConfig, config_hash
from .data.universe import BROWSER_HEADERS
from .timeutil import IST, now_ist, parse_iso

if TYPE_CHECKING:
    from .services import Services

log = logging.getLogger(__name__)

LEVELS = {"sector": "Sector", "industry": "Industry", "basic_industry": "Basic industry"}
UNCLASSIFIED = "Unclassified"
QUOTE_URL = "https://www.nseindia.com/api/quote-equity?symbol={symbol}"
HOME_URL = "https://www.nseindia.com/"
PERIODS = {"1w": 5, "1m": 21, "3m": 63, "6m": 126, "9m": 189, "12m": 252}
RANK_LAGS = {"1w": 5, "4w": 20, "13w": 65, "26w": 130}


# ---------------------------------------------------------------- NSE classification
def _clean(v: Any) -> str | None:
    if not isinstance(v, str):
        return None
    t = " ".join(v.split())
    return None if t in ("", "-", "NA", "N/A", "null") else t


def parse_quote_industry(payload: Any) -> dict[str, str | None] | None:
    """The 4-level NSE classification from a quote-equity answer (``industryInfo``:
    macro / sector / industry / basicIndustry; older answers only carry
    ``info.industry`` / ``metadata.industry`` = the basic industry)."""
    if not isinstance(payload, dict):
        return None
    info = payload.get("industryInfo") if isinstance(payload.get("industryInfo"), dict) else {}
    out = {
        "macro": _clean(info.get("macro")),
        "sector": _clean(info.get("sector")),
        "industry": _clean(info.get("industry")),
        "basic_industry": _clean(info.get("basicIndustry")),
    }
    if not out["basic_industry"]:
        for key in ("metadata", "info"):
            part = payload.get(key)
            if isinstance(part, dict) and _clean(part.get("industry")):
                out["basic_industry"] = _clean(part.get("industry"))
                break
    return out if any(out.values()) else None


class NseIndustryFetcher:
    """Fetches the classification of many symbols over one warmed NSE session."""

    def __init__(self, session_factory: Callable[[], Any] = requests.Session, sleep: Callable[[float], None] = time.sleep, timeout: float = 20.0):
        self.session_factory = session_factory
        self.sleep = sleep
        self.timeout = timeout

    def fetch(
        self,
        symbols: list[str],
        spacing: float = 0.4,
        progress: Callable[[int, int], None] | None = None,
        stop_after_failures: int = 8,
        should_stop: Callable[[], bool] | None = None,
    ) -> tuple[dict[str, tuple[dict[str, Any] | None, str | None]], str | None]:
        """{symbol: (classification or None, error or None)} and the reason the batch
        stopped early (None when it ran through)."""
        out: dict[str, tuple[dict[str, Any] | None, str | None]] = {}
        session = self.session_factory()
        session.headers.update({**BROWSER_HEADERS, "Accept": "application/json,text/html,*/*"})

        def warm() -> None:
            try:
                session.get(HOME_URL, timeout=self.timeout)
            except Exception:  # the quote request reports the real problem
                pass

        warm()
        failures = 0
        stopped: str | None = None
        try:
            for n, sym in enumerate(symbols):
                if should_stop and should_stop():
                    stopped = "stopped"
                    break
                err: str | None = None
                for attempt in range(2):
                    try:
                        resp = session.get(QUOTE_URL.format(symbol=quote(sym, safe="")), timeout=self.timeout)
                    except Exception as exc:
                        err = f"{type(exc).__name__}: {exc}"[:200]
                        break
                    if resp.status_code in (401, 403) and attempt == 0:
                        warm()  # cookies expired
                        continue
                    if resp.status_code == 404:
                        out[sym] = (None, "not found at NSE")
                        err = None
                        break
                    if resp.status_code != 200 or not resp.content:
                        err = f"HTTP {resp.status_code}"
                        break
                    try:
                        parsed = parse_quote_industry(resp.json())
                    except ValueError:
                        err = "answer is not JSON"
                        break
                    out[sym] = (parsed, None if parsed else "no industry in the NSE answer")
                    err = None
                    break
                if err is not None:
                    failures += 1
                    out[sym] = (None, err)
                    if failures >= stop_after_failures:
                        stopped = f"{failures} requests in a row failed (last: {err}); NSE may be blocking - try again later"
                        break
                else:
                    failures = 0
                if progress:
                    progress(n + 1, len(symbols))
                if n + 1 < len(symbols):
                    self.sleep(spacing)
        finally:
            try:
                session.close()
            except Exception:
                pass
        return out, stopped


def load_classification(engine) -> dict[str, dict[str, Any]]:
    t = db.stock_industry
    with engine.connect() as conn:
        return {r["symbol"]: dict(r) for r in conn.execute(select(t)).mappings()}


def save_classification(engine, rows: dict[str, tuple[dict[str, Any] | None, str | None]], source: str = "nse_quote") -> int:
    """Upsert results. A failed refetch never erases a classification that was found
    earlier (only its error is recorded)."""
    t = db.stock_industry
    now = db.now_ist_iso()
    saved = 0
    with engine.begin() as conn:
        have = {r["symbol"]: dict(r) for r in conn.execute(select(t).where(t.c.symbol.in_(list(rows)))).mappings()}
        for sym, (cls, err) in rows.items():
            old = have.get(sym)
            if cls is None and old is not None and (old.get("basic_industry") or old.get("sector")):
                conn.execute(t.update().where(t.c.symbol == sym).values(error=err, fetched_at=now))
                continue
            values = {"macro": None, "sector": None, "industry": None, "basic_industry": None, **(cls or {}), "source": source, "fetched_at": now, "error": err}
            if old is None:
                conn.execute(t.insert().values(symbol=sym, **values))
            else:
                conn.execute(t.update().where(t.c.symbol == sym).values(**values))
            saved += 1 if cls else 0
    return saved


def due_for_fetch(symbols: list[str], have: dict[str, dict[str, Any]], max_age_days: int, now: datetime, retry_errors_days: int = 7) -> list[str]:
    out = []
    for sym in symbols:
        row = have.get(sym)
        if row is None:
            out.append(sym)
            continue
        fetched = parse_iso(row.get("fetched_at"))
        age = (now - fetched).days if fetched else 10**6
        found = bool(row.get("basic_industry") or row.get("industry") or row.get("sector"))
        if (found and age >= max_age_days) or (not found and age >= retry_errors_days):
            out.append(sym)
    return out


# ---------------------------------------------------------------- computation
def _days(idx) -> pd.DatetimeIndex:
    """Session dates (IST calendar days, tz-naive) of candle start times."""
    d = pd.DatetimeIndex(idx)
    if d.tz is not None:
        d = d.tz_convert(IST).tz_localize(None)
    return d.normalize()


def _composite(rets: dict[str, float | None], weights: dict[str, float], required: tuple[str, ...] = ()) -> tuple[float | None, bool]:
    """Weighted composite of the period returns and whether it is partial. Periods in
    ``required`` must exist; a missing longer period (a young listing) re-weights the
    available ones (ASSUMPTION, GroupRankConfig.composite_required)."""
    total = wsum = 0.0
    for k, w in weights.items():
        v = rets.get(k)
        if v is None or not math.isfinite(v):
            if not required or k in required:
                return None, False
            continue
        total += w * v
        wsum += w
    full = sum(weights.values())
    if wsum <= 0:
        return None, False
    return total * full / wsum, wsum < full


def _ret(values: np.ndarray, n: int, pos: int | None = None) -> float | None:
    p = len(values) - 1 if pos is None else pos
    if p - n < 0 or p >= len(values):
        return None
    a, b = values[p - n], values[p]
    if not (np.isfinite(a) and np.isfinite(b)) or a <= 0:
        return None
    return float(b / a - 1.0)


def _rs_ratings(scores: dict[str, float]) -> dict[str, int]:
    """Percentile ratings 1-99 (99 = strongest)."""
    if not scores:
        return {}
    items = sorted(scores.items(), key=lambda kv: kv[1])
    n = len(items)
    if n == 1:
        return {items[0][0]: 99}
    return {sym: int(round(1 + 98 * i / (n - 1))) for i, (sym, _) in enumerate(items)}


def stock_metrics(df: pd.DataFrame, cfg: GroupRankConfig) -> dict[str, Any] | None:
    """Per-stock returns, composite and breadth flags from completed daily candles."""
    if df is None or df.empty:
        return None
    close = df["close"].to_numpy(dtype=float)
    high = df["high"].to_numpy(dtype=float)
    adj = df["adj_close"].to_numpy(dtype=float) if "adj_close" in df.columns else np.full(len(df), np.nan)
    rc = adj if np.isfinite(adj[-min(len(adj), 260):]).mean() > 0.95 else close  # returns: adjusted close when the cache has it
    rets = {k: _ret(rc, n) for k, n in PERIODS.items()}
    last = float(close[-1])
    w = high[-252:]
    hi52 = float(np.nanmax(w)) if np.isfinite(w).any() else None
    sma50 = float(np.nanmean(close[-50:])) if len(close) >= 50 else None
    sma200 = float(np.nanmean(close[-200:])) if len(close) >= 200 else None
    new_high_week = bool(len(high) >= 252 and np.nanmax(high[-5:]) >= np.nanmax(high[-252:]))
    comp, partial = _composite(rets, cfg.weights, cfg.composite_required)
    return {
        "last_close": last,
        "last_date": pd.Timestamp(df.index[-1]).date().isoformat(),
        "returns": rets,
        "composite": comp,
        "composite_partial": partial,
        "high_52w": hi52,
        "pct_from_high": (last / hi52 - 1.0) if hi52 else None,
        "near_high": bool(hi52 and last >= (1.0 - cfg.near_high_pct) * hi52),
        "above_50": None if sma50 is None else bool(last > sma50),
        "above_200": None if sma200 is None else bool(last > sma200),
        "new_high_week": new_high_week if len(high) >= 252 else None,
        "bars": int(len(close)),
        "uses_adj_close": rc is adj,
    }


def group_index(frames: dict[str, pd.DataFrame], members: list[str], grid: pd.DatetimeIndex, max_move: float) -> tuple[pd.Series, pd.Series, int]:
    """Equal-weighted daily-rebalanced index (base 100) on ``grid``, the number of members
    contributing each day and the number of daily moves left out as bad prints."""
    rets = []
    priced = pd.Series(False, index=grid)
    excluded = 0
    for sym in members:
        df = frames.get(sym)
        if df is None or df.empty:
            continue
        adj = df["adj_close"].to_numpy(dtype=float) if "adj_close" in df.columns else np.full(len(df), np.nan)
        use_adj = np.isfinite(adj[-min(len(adj), 260):]).mean() > 0.95
        s = pd.Series(adj if use_adj else df["close"].to_numpy(dtype=float), index=_days(df.index))
        s = s[~s.index.duplicated(keep="last")].dropna()
        on_grid = s.reindex(grid)
        priced |= on_grid.notna()
        prev = on_grid.ffill().shift(1)  # the last close before a gap: the move counts the day trading resumes
        r = on_grid / prev - 1.0
        bad = r.abs() > max_move
        excluded += int(bad.sum())
        rets.append(r.mask(bad))
    if not rets:
        return pd.Series(np.nan, index=grid), pd.Series(0, index=grid), 0
    m = pd.concat(rets, axis=1)
    count = m.notna().sum(axis=1)
    g = m.mean(axis=1, skipna=True).fillna(0.0)
    idx = pd.Series(np.nan, index=grid)
    if priced.any():
        start = int(np.argmax(priced.to_numpy()))  # the index starts (100) on the first day a member traded
        g.iloc[start] = 0.0
        idx.iloc[start:] = 100.0 * (1.0 + g.iloc[start:]).cumprod()
    return idx, count, excluded


def compute(
    stocks: list[dict[str, Any]],
    frames: dict[str, pd.DataFrame],
    bench: pd.Series | None,
    cfg: GroupRankConfig,
    levels: tuple[str, ...] = tuple(LEVELS),
) -> dict[str, Any]:
    """Rank the groups of every level. ``stocks``: [{symbol, company, groups: {level: name}}];
    ``frames``: completed daily candles per symbol."""
    metrics: dict[str, dict[str, Any]] = {}
    for st in stocks:
        m = stock_metrics(frames.get(st["symbol"]), cfg)
        if m is not None:
            metrics[st["symbol"]] = m
    ratings = _rs_ratings({k: v["composite"] for k, v in metrics.items() if v["composite"] is not None})
    for sym, m in metrics.items():
        m["rs_rating"] = ratings.get(sym)
    dates = sorted({t for df in frames.values() if df is not None and len(df) for t in _days(df.index[-(cfg.history_sessions + 5):])})
    grid = pd.DatetimeIndex(dates[-(cfg.history_sessions + 1):]) if dates else pd.DatetimeIndex([])
    bench_rets: dict[str, float | None] = {}
    if bench is not None and len(grid):
        b = bench.copy()
        b.index = _days(b.index)
        b = b[~b.index.duplicated(keep="last")].reindex(grid).ffill()
        bv = b.to_numpy(dtype=float)
        bench_rets = {k: _ret(bv, n) for k, n in PERIODS.items()}
    out: dict[str, Any] = {"levels": {}, "stocks": metrics, "asof": grid[-1].date().isoformat() if len(grid) else None, "benchmark_returns": bench_rets}
    for level in levels:
        by_group: dict[str, list[str]] = {}
        for st in stocks:
            name = (st.get("groups") or {}).get(level) or UNCLASSIFIED
            by_group.setdefault(name, []).append(st["symbol"])
        rows: list[dict[str, Any]] = []
        idx_values: dict[str, np.ndarray] = {}
        for name, syms in by_group.items():
            have = [s for s in syms if s in metrics]
            row: dict[str, Any] = {"name": name, "members": len(syms), "with_data": len(have), "classified": name != UNCLASSIFIED}
            if have and len(grid) > 1:
                idx, count, excluded = group_index(frames, have, grid, cfg.max_daily_move)
                v = idx.to_numpy(dtype=float)
                idx_values[name] = v
                row["returns"] = {k: _ret(v, n) for k, n in PERIODS.items()}
                row["composite"], row["composite_partial"] = _composite(row["returns"], cfg.weights, cfg.composite_required)
                row["excluded_moves"] = excluded
                row["vs_benchmark"] = {
                    k: (None if row["returns"].get(k) is None or bench_rets.get(k) is None else (1 + row["returns"][k]) / (1 + bench_rets[k]) - 1)
                    for k in ("1m", "3m", "6m", "12m")
                }
                ms = [metrics[s] for s in have]

                def share(key: str) -> float | None:
                    vals = [x[key] for x in ms if x[key] is not None]
                    return (sum(1 for x in vals if x) / len(vals)) if vals else None

                row["breadth"] = {"above_50": share("above_50"), "above_200": share("above_200"), "near_high": share("near_high"), "new_high_week": share("new_high_week")}
                leaders = sorted((s for s in have if metrics[s]["composite"] is not None), key=lambda s: -metrics[s]["composite"])[:3]
                row["leaders"] = [{"symbol": s, "rs_rating": metrics[s]["rs_rating"], "composite": metrics[s]["composite"]} for s in leaders]
                row["index"] = [round(float(x), 4) if np.isfinite(x) else None for x in v[-260:]]
            else:
                row.update({"returns": {}, "composite": None, "composite_partial": False, "breadth": {}, "leaders": [], "vs_benchmark": {}, "excluded_moves": 0, "index": []})
            row["ranked"] = bool(row["classified"] and row["with_data"] >= cfg.min_members and row["composite"] is not None)
            rows.append(row)
        ranked = [r for r in rows if r["ranked"]]
        for i, r in enumerate(sorted(ranked, key=lambda r: -r["composite"])):
            r["rank"] = i + 1
        # earlier ranks from the index up to that day only (no look-ahead)
        for lag_key, lag in RANK_LAGS.items():
            past: dict[str, float] = {}
            for r in ranked:
                v = idx_values.get(r["name"])
                if v is None:
                    continue
                pos = len(v) - 1 - lag
                c, _ = _composite({k: _ret(v, n, pos) for k, n in PERIODS.items()}, cfg.weights, cfg.composite_required)
                if c is not None:
                    past[r["name"]] = c
            order = {name: i + 1 for i, (name, _) in enumerate(sorted(past.items(), key=lambda kv: -kv[1]))}
            for r in ranked:
                r[f"rank_{lag_key}"] = order.get(r["name"])
        g_ratings = _rs_ratings({r["name"]: r["composite"] for r in ranked})
        for r in rows:
            r.setdefault("rank", None)
            for lag_key in RANK_LAGS:
                r.setdefault(f"rank_{lag_key}", None)
            r["rs_rating"] = g_ratings.get(r["name"])
            r["change_1w"] = None if r["rank"] is None or r["rank_1w"] is None else r["rank_1w"] - r["rank"]
            r["change_4w"] = None if r["rank"] is None or r["rank_4w"] is None else r["rank_4w"] - r["rank"]
        rows.sort(key=lambda r: (r["rank"] is None, r["rank"] or 0, -(r["with_data"])))
        out["levels"][level] = {
            "groups": rows,
            "ranked": len(ranked),
            "members": {name: syms for name, syms in by_group.items()},
            "unclassified": len(by_group.get(UNCLASSIFIED, [])),
        }
    return out


# ---------------------------------------------------------------- service
class GroupService:
    """Background computation + cache (memory and ``data/industry_groups.json``) and the
    background NSE classification fetch."""

    def __init__(self, services: "Services", cfg: GroupRankConfig | None = None, fetcher: NseIndustryFetcher | None = None):
        from .config import DEFAULT_GROUP_RANK_CONFIG

        self.s = services
        self.cfg = cfg or DEFAULT_GROUP_RANK_CONFIG
        self.fetcher = fetcher or NseIndustryFetcher()
        self.job: dict[str, Any] = {"state": "idle"}
        self.cls_job: dict[str, Any] = {"state": "idle"}
        self._result: dict[str, Any] | None = None
        self._lock = threading.Lock()
        self._rerun = False  # inputs changed while a computation ran: compute once more after it
        self._cls_auto_tried = False
        self._stop = threading.Event()

    @property
    def path(self):
        return self.s.settings.data_dir / "industry_groups.json"

    def result(self) -> dict[str, Any] | None:
        if self._result is None and self.path.exists():
            try:
                self._result = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self._result = None
        return self._result

    # ---- classification
    def classification_status(self) -> dict[str, Any]:
        members = [st.symbol for st in self.s.universe.members("all", None).stocks]
        have = load_classification(self.s.engine)
        found = sum(1 for m in members if (have.get(m) or {}).get("basic_industry") or (have.get(m) or {}).get("industry"))
        errors = sum(1 for m in members if (have.get(m) or {}).get("error") and not ((have.get(m) or {}).get("basic_industry") or (have.get(m) or {}).get("industry")))
        last = max((r["fetched_at"] for r in have.values() if r.get("fetched_at")), default=None)
        due = due_for_fetch(members, have, self.cfg.classification_max_age_days, now_ist())
        return {"universe": len(members), "classified": found, "errors": errors, "due": len(due), "last_fetch": last, "job": dict(self.cls_job), "network_enabled": self.s.settings.network_enabled}

    def start_classification(self, force: bool = False, background: bool = True) -> dict[str, Any]:
        if not self.s.settings.network_enabled:
            return {"state": "offline", "message": "network disabled (PAS_NETWORK=0)"}
        with self._lock:
            if self.cls_job.get("state") == "running":
                return dict(self.cls_job)
            self.cls_job = {"state": "running", "started_at": db.now_ist_iso(), "done": 0, "total": 0}
            job = self.cls_job
        if background:
            threading.Thread(target=self._run_classification, args=(job, force), name="nse-industry", daemon=True).start()
        else:
            self._run_classification(job, force)
        return dict(job)

    def _run_classification(self, job: dict[str, Any], force: bool) -> None:
        try:
            members = [st.symbol for st in self.s.universe.members("all", None).stocks]
            have = load_classification(self.s.engine)
            todo = members if force else due_for_fetch(members, have, self.cfg.classification_max_age_days, now_ist())
            job["total"] = len(todo)
            if todo:
                res, stopped = self.fetcher.fetch(
                    todo,
                    spacing=self.cfg.classification_spacing_s,
                    progress=lambda d, t: job.update(done=d),
                    should_stop=self._stop.is_set,
                )
                found = save_classification(self.s.engine, res)
                job.update(found=found, failed=sum(1 for v in res.values() if v[0] is None), stopped=stopped)
                # rank with the new classification before this job reports done (a ranking that
                # is already running computes once more), so no poller sees both jobs idle while
                # the ranking still predates the classification
                self.start(background=False)
            job.update(state="done" if not job.get("stopped") else "partial", finished_at=db.now_ist_iso())
        except Exception as exc:
            log.exception("NSE industry classification failed")
            job.update(state="error", error=f"{type(exc).__name__}: {exc}", finished_at=db.now_ist_iso())

    # ---- ranking
    def _inputs(self) -> tuple[list[dict[str, Any]], dict[str, pd.DataFrame], pd.Series | None]:
        s = self.s
        cutoff = s.calendar.latest_completed_bar_end("1d", now_ist())
        last_start = pd.Timestamp(cutoff).tz_convert(IST).normalize() + pd.Timedelta(hours=9, minutes=15)
        cls = load_classification(s.engine)
        stocks = []
        frames: dict[str, pd.DataFrame] = {}
        keep = max(self.cfg.history_sessions, 260) + 10
        for st in s.universe.members("all", None).stocks:
            c = cls.get(st.symbol) or {}
            stocks.append(
                {
                    "symbol": st.symbol,
                    "company": st.company,
                    "groups": {"sector": c.get("sector") or st.industry, "industry": c.get("industry"), "basic_industry": c.get("basic_industry")},
                }
            )
            df = s.store.load_current(st.symbol, "1d")
            if df is None or df.empty:
                continue
            df = df[pd.DatetimeIndex(df.index) <= last_start]  # completed candles only
            if len(df):
                frames[st.symbol] = df.iloc[-keep:]
        bench = None
        try:
            b = s.indices.frame(self.cfg.benchmark, "1d", cutoff)
            if b is not None and not b.empty:
                bench = b["close"].astype(float)
        except Exception as exc:
            log.info("industry groups: benchmark %s unavailable: %s", self.cfg.benchmark, exc)
        return stocks, frames, bench

    def start(self, background: bool = True) -> dict[str, Any]:
        with self._lock:
            if self.job.get("state") == "running":
                # the running computation may have read its inputs before this change (e.g. a
                # classification stored just now): it computes once more before it ends
                self._rerun = True
                return dict(self.job)
            self.job = {"state": "running", "started_at": db.now_ist_iso()}
            job = self.job
        if background:
            threading.Thread(target=self._run, args=(job,), name="industry-groups", daemon=True).start()
        else:
            self._run(job)
        return dict(job)

    def _run(self, job: dict[str, Any]) -> None:
        while True:
            with self._lock:
                self._rerun = False
            outcome = self._compute()
            with self._lock:
                if self._rerun and outcome["state"] == "done":
                    continue  # an input changed meanwhile: once more; the job stays "running"
                job.update(outcome)
                return

    def _compute(self) -> dict[str, Any]:
        """One computation; returns the job's final fields (state done / error)."""
        t0 = time.time()
        try:
            stocks, frames, bench = self._inputs()
            res = compute(stocks, frames, bench, self.cfg)
            cls = self.classification_status()
            company = {st["symbol"]: st["company"] for st in stocks}
            res.update(
                {
                    "computed_at": db.now_ist_iso(),
                    "provider": self.s.store.provider_name,
                    "price_basis": self.s.store.price_basis,
                    "universe": len(stocks),
                    "with_data": len(frames),
                    "benchmark": self.cfg.benchmark if bench is not None else None,
                    "config": {"version": self.cfg.version, "hash": config_hash(self.cfg), **{k: v for k, v in asdict(self.cfg).items() if k != "version"}},
                    "classification": {k: cls[k] for k in ("universe", "classified", "last_fetch")},
                    "companies": company,
                    "seconds": round(time.time() - t0, 1),
                }
            )
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(res, default=str), encoding="utf-8")
            tmp.replace(self.path)
            self._result = res
            return {"state": "done", "finished_at": db.now_ist_iso(), "seconds": res["seconds"]}
        except Exception as exc:
            log.exception("industry group ranking failed")
            return {"state": "error", "error": f"{type(exc).__name__}: {exc}", "finished_at": db.now_ist_iso()}

    def stale(self) -> bool:
        res = self.result()
        if res is None:
            return True
        if res.get("provider") != self.s.store.provider_name or res.get("price_basis") != self.s.store.price_basis:
            return True
        latest = self.s.calendar.latest_completed_bar_end("1d", now_ist()).date().isoformat()
        computed = parse_iso(res.get("computed_at"))
        # recompute when a newer completed session exists, at most every 10 minutes
        return (res.get("asof") or "") < latest and (computed is None or now_ist() - computed > timedelta(minutes=10))

    def overview(self, level: str) -> dict[str, Any]:
        if level not in LEVELS:
            raise ValueError(f"level: one of {', '.join(LEVELS)}")
        if self.stale() and self.job.get("state") != "running":
            self.start()
        # first visit: fetch the NSE classification in the background when most stocks lack
        # it (only with background jobs on: tests and offline runs never reach NSE)
        if not self._cls_auto_tried and self.s.settings.network_enabled and self.s.settings.scheduler_enabled and self.cls_job.get("state") == "idle":
            self._cls_auto_tried = True
            st = self.classification_status()
            if st["universe"] and st["due"] > 0.2 * st["universe"]:
                self.start_classification()
        res = self.result()
        cls = self.classification_status()
        base = {"level": level, "levels": LEVELS, "job": dict(self.job), "classification": cls}
        if res is None:
            return {**base, "ready": False}
        lv = res["levels"].get(level) or {"groups": [], "ranked": 0, "unclassified": 0}
        return {
            **base,
            "ready": True,
            "asof": res.get("asof"),
            "computed_at": res.get("computed_at"),
            "provider": res.get("provider"),
            "universe": res.get("universe"),
            "with_data": res.get("with_data"),
            "benchmark": res.get("benchmark"),
            "benchmark_returns": res.get("benchmark_returns"),
            "config": res.get("config"),
            "groups": [{k: v for k, v in g.items() if k != "index"} for g in lv["groups"]],
            "ranked": lv["ranked"],
            "unclassified": lv["unclassified"],
            "stale": self.stale(),
        }

    def members(self, level: str, group: str) -> dict[str, Any]:
        res = self.result()
        if res is None:
            return {"ready": False, "items": []}
        lv = res["levels"].get(level)
        if lv is None:
            raise ValueError(f"unknown level {level!r}")
        syms = lv["members"].get(group)
        if syms is None:
            raise KeyError(group)
        g = next((x for x in lv["groups"] if x["name"] == group), None)
        items = []
        for sym in syms:
            m = res["stocks"].get(sym)
            items.append({"symbol": sym, "company": res.get("companies", {}).get(sym), **(m or {"returns": {}, "composite": None, "rs_rating": None})})
        items.sort(key=lambda x: (x.get("rs_rating") is None, -(x.get("rs_rating") or 0)))
        return {"ready": True, "level": level, "group": g, "items": items, "asof": res.get("asof"), "benchmark_returns": res.get("benchmark_returns")}

    def dataset_row(self) -> dict[str, Any]:
        st = self.classification_status()
        res = self.result()
        return {
            "key": "industry",
            "name": "NSE industry classification (industry groups)",
            "status": "running" if st["job"].get("state") == "running" else ("ok" if st["classified"] else "missing"),
            "detail": f"{st['classified']} of {st['universe']} stocks classified" + (f"; {st['errors']} not found" if st["errors"] else "") + (f"; group ranking as of {res.get('asof')}" if res else ""),
            "updated": st["last_fetch"],
            "job": st["job"],
        }
