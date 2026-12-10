"""Data status, data health checks and the debug-log export.

* **Coverage** (``coverage``): for every cached interval of the active data source,
  how many universe stocks are downloaded, up to date (hold the latest completed
  candle), stale, missing, failed or still on the other data source, and how many
  years of history they hold. Cheap: metadata + file existence only.
* **Health** (``HealthChecker``): reads every cached candle file of one interval in
  a background job and checks it (duplicates, order, impossible OHLC, missing NSE
  sessions, big overnight gaps, splits / bonus issues that look unadjusted, zero
  volume, flat prints, stale last candle, short history). Results are kept in
  memory and in ``data/data_health_<interval>.json``. Findings are diagnostics
  only: nothing is changed, filled or dropped (hard rule 6).
* **Export** (``export_zip``): a zip for debugging - log files, the in-memory log
  tail, health / status JSON, download errors, cache metadata, recent scans and
  settings. Secrets are never included: the OpenAlgo API key is removed from the
  settings and scrubbed from every text file; absolute paths are shortened.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import os
import statistics
import threading
import zipfile
from collections import Counter, deque
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd
from sqlalchemy import desc, func, select

from . import database as db
from .timeutil import IST, now_ist, parse_iso

if TYPE_CHECKING:
    from .services import Services

log = logging.getLogger(__name__)

INTERVALS = {"1d": ("1d", "Daily"), "1wk": ("1w", "Weekly"), "1h": ("1h", "Hourly")}
BUCKETS = [(0.0, 1.0, "< 1 y"), (1.0, 3.0, "1-3 y"), (3.0, 5.0, "3-5 y"), (5.0, 10.0, "5-10 y"), (10.0, 20.0, "10-20 y"), (20.0, 1e9, "20 y +")]
STATE_LABELS = {
    "ok": "Up to date",
    "stale": "Stale",
    "missing": "Not downloaded",
    "error": "Download failed",
    "other_source": "On the other data source",
}


# ---------------------------------------------------------------- in-memory log tail
class RingLogHandler(logging.Handler):
    """Keeps the last ``capacity`` log lines (INFO and above) for the debug export."""

    def __init__(self, capacity: int = 3000):
        super().__init__(level=logging.INFO)
        self.lines: deque[str] = deque(maxlen=capacity)
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.lines.append(self.format(record))
        except Exception:  # pragma: no cover - logging must never raise
            pass


LOG_TAIL = RingLogHandler()


def install_log_tail() -> None:
    root = logging.getLogger()
    if LOG_TAIL not in root.handlers:
        root.addHandler(LOG_TAIL)


# ---------------------------------------------------------------- coverage
def _bar_start_threshold(end: datetime, tf: str) -> pd.Timestamp:
    """Earliest bar start that still counts as 'holds the latest completed candle'."""
    e = pd.Timestamp(end).tz_convert(IST)
    day = e.normalize()
    if tf == "1d":
        return day + pd.Timedelta(hours=9, minutes=15)
    if tf == "1w":
        return day - pd.Timedelta(days=int(day.weekday())) + pd.Timedelta(hours=9, minutes=15)
    return e - pd.Timedelta(minutes=75)  # hourly: the 15:15 bar is only 15 minutes long


def _years(first: str | None, last: str | None) -> float | None:
    a, b = parse_iso(first), parse_iso(last)
    if a is None or b is None:
        return None
    return round((b - a).days / 365.25, 2)


def symbol_rows(s: "Services", interval: str, now: datetime | None = None) -> list[dict[str, Any]]:
    """Per-stock cache state of the active data source for one interval."""
    now = now or now_ist()
    tf = INTERVALS[interval][0]
    members = s.universe.members("all", None).stocks
    metas = s.store.all_meta(interval)
    prov, basis = s.store.provider_name, s.store.price_basis
    threshold = _bar_start_threshold(s.calendar.latest_completed_bar_end(tf, now), tf)
    failures = s.market_data._recent_failures(interval, now)
    rows: list[dict[str, Any]] = []
    for st in members:
        m = metas.get(st.symbol)
        exists = s.store.path(st.symbol, interval).exists()
        current = bool(m and m.get("provider") == prov and (m.get("price_basis") or "") == basis and exists)
        if current and m.get("status") == "ok":
            last = parse_iso(m.get("last_ts"))
            state = "ok" if last is not None and pd.Timestamp(last) >= threshold else "stale"
        elif current or (m and m.get("status") == "error" and m.get("provider") == prov) or st.symbol in failures:
            state = "error"
        elif m and m.get("status") == "ok":
            state = "other_source"
        else:
            state = "missing"
        mine = m if (current or state == "error") else None
        rows.append(
            {
                "symbol": st.symbol,
                "company": st.company,
                "industry": st.industry,
                "state": state,
                "first_ts": mine.get("first_ts") if mine else None,
                "last_ts": mine.get("last_ts") if mine else None,
                "rows": mine.get("rows") if mine else None,
                "years": _years(mine.get("first_ts"), mine.get("last_ts")) if mine else None,
                "last_fetch_at": mine.get("last_fetch_at") if mine else None,
                "history_period": mine.get("history_period") if mine else None,
                "error": (mine.get("error") if mine else None) or (f"no data at {failures[st.symbol]}" if st.symbol in failures and state == "error" else None),
                "notes": mine.get("notes") if mine else None,
                "provider": m.get("provider") if m else None,
            }
        )
    return rows


def interval_summary(s: "Services", interval: str, now: datetime | None = None, rows: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    now = now or now_ist()
    tf, label = INTERVALS[interval]
    rows = rows if rows is not None else symbol_rows(s, interval, now)
    counts = Counter(r["state"] for r in rows)
    have = [r for r in rows if r["state"] in ("ok", "stale")]
    years = [r["years"] for r in have if r["years"] is not None]
    n = len(rows)
    buckets = [{"label": lab, "count": sum(1 for y in years if lo <= y < hi)} for lo, hi, lab in BUCKETS]
    threshold = _bar_start_threshold(s.calendar.latest_completed_bar_end(tf, now), tf)
    downloaded = counts["ok"] + counts["stale"]
    if n == 0:
        status, text = "empty", "The universe is empty (no NIFTY 500 list loaded yet)."
    elif counts["missing"] + counts["other_source"] == 0 and counts["stale"] == 0:
        status = "complete" if counts["error"] == 0 else "complete_with_errors"
        text = "Download complete and up to date" + (f"; {counts['error']} stocks without data" if counts["error"] else "")
    elif counts["missing"] + counts["other_source"] == 0:
        status, text = "stale", f"Download complete; {counts['stale']} stocks wait for the newest candle (the next scan downloads it)"
    else:
        status, text = "incomplete", f"{counts['missing'] + counts['other_source']} of {n} stocks not downloaded yet"
    prog = dict(s.market_data.progress.get(interval) or {})
    if prog.get("state") == "downloading":
        status = "downloading"
        text = f"Downloading ({prog.get('mode')}): {prog.get('done', 0)} of {prog.get('total', 0)} stocks"
    return {
        "interval": interval,
        "timeframe": tf,
        "label": label,
        "universe": n,
        "counts": {k: counts.get(k, 0) for k in STATE_LABELS},
        "downloaded": downloaded,
        "downloaded_pct": round(100.0 * downloaded / n, 1) if n else 0.0,
        "up_to_date_pct": round(100.0 * counts["ok"] / n, 1) if n else 0.0,
        "status": status,
        "status_text": text,
        "expected_last_bar": threshold.isoformat(),
        "latest_bar": max((r["last_ts"] for r in have if r["last_ts"]), default=None),
        "earliest_bar": min((r["first_ts"] for r in have if r["first_ts"]), default=None),
        "median_years": round(statistics.median(years), 1) if years else None,
        "max_years": round(max(years), 1) if years else None,
        "buckets": buckets,
        "progress": prog or None,
        "last_fetch": max((r["last_fetch_at"] for r in have if r["last_fetch_at"]), default=None),
    }


def datasets(s: "Services") -> list[dict[str, Any]]:
    """Other data sets the app downloads (index history, NSE lists, F&O bhavcopy, ...)."""
    out: list[dict[str, Any]] = []
    idx = s.indices.store.all_meta("1d")
    ok = [m for m in idx.values() if m.get("status") == "ok"]
    out.append(
        {
            "key": "indices",
            "name": "NSE index history (official)",
            "status": "ok" if ok else "missing",
            "detail": f"{len(ok)} indices cached" + (f", {len(idx) - len(ok)} failed" if len(idx) > len(ok) else ""),
            "first": min((m["first_ts"] for m in ok if m.get("first_ts")), default=None),
            "last": max((m["last_ts"] for m in ok if m.get("last_ts")), default=None),
            "updated": max((m["last_fetch_at"] for m in ok if m.get("last_fetch_at")), default=None),
            "job": {k: v for k, v in (s.index_job or {}).items() if k in ("state", "phase", "started_at", "finished_at", "error", "progress")},
        }
    )
    uni = s.universe.status()
    names = {"nifty500": "NIFTY 500 list", "fno": "F&O stock list", "recent_ipos": "Recent IPO list (NSE past issues)", "holidays": "NSE holiday calendar"}
    for key, name in names.items():
        u = uni.get(key) or {}
        out.append(
            {
                "key": key,
                "name": name,
                "status": "error" if u.get("last_attempt_status") == "error" else ("ok" if u.get("last_success") else "missing"),
                "detail": (f"{u.get('last_success_rows')} rows" if u.get("last_success_rows") is not None else "") + (f"; last error: {u.get('last_error')}" if u.get("last_error") else ""),
                "updated": u.get("last_success"),
            }
        )
    # holidays: the committed nse_holidays.json is a valid calendar even before the first
    # online refresh; what matters is whether the current year is covered.
    hol = out[-1]
    years = sorted(s.calendar.covered_years)
    this_year = now_ist().year
    note = "" if hol["updated"] else " (bundled list; not refreshed online yet)"
    hol["detail"] = f"years {', '.join(str(y) for y in years)}{note}" + (f"; {hol['detail']}" if hol["detail"] else "")
    if this_year not in years:
        hol["status"] = "missing"
        hol["detail"] = f"{this_year} not covered - sessions of {this_year} cannot be checked; " + hol["detail"]
    elif hol["status"] == "missing":
        hol["status"] = "ok"
    try:
        f = s.fno.status()
        ses = f["sessions"]
        out.append(
            {
                "key": "bhavcopy",
                "name": "NSE bhavcopy (F&O, equity, index)",
                "status": "ok" if ses["stored"] else "missing",
                "detail": f"{ses['stored']} sessions" + (f"; {len(ses['missing'])} missing" if ses["missing"] else "") + (f"; {len(ses['errors'])} errors" if ses["errors"] else ""),
                "first": ses["first"],
                "last": ses["last"],
                "updated": (f.get("job") or {}).get("finished_at"),
                "job": {k: v for k, v in (f.get("job") or {}).items() if k in ("state", "phase", "started_at", "finished_at", "error", "progress")},
            }
        )
    except Exception as exc:  # pragma: no cover - status must not fail the page
        out.append({"key": "bhavcopy", "name": "NSE bhavcopy", "status": "error", "detail": str(exc)})
    for extra in getattr(s, "extra_dataset_status", []):
        try:
            out.append(extra())
        except Exception as exc:  # pragma: no cover
            log.warning("dataset status failed: %s", exc)
    return out


def coverage(s: "Services") -> dict[str, Any]:
    now = now_ist()
    return {
        "time": now.isoformat(timespec="seconds"),
        "source": s.datasource.public(check=False),
        "intervals": [interval_summary(s, iv, now) for iv in INTERVALS],
        "datasets": datasets(s),
        "active_scans": [
            {k: x.get(k) for k in ("scan_id", "timeframe", "universe", "phase", "message", "processed_symbols", "total_symbols", "trigger", "started_at")} for x in s.scans.active()
        ],
        "network_enabled": s.settings.network_enabled,
        "storage": s.storage.summary(),
    }


def recent_errors(s: "Services", limit: int = 200) -> dict[str, Any]:
    t = db.download_errors
    with s.engine.connect() as conn:
        rows = conn.execute(select(t).order_by(desc(t.c.id)).limit(limit)).mappings().all()
        total = conn.execute(select(func.count()).select_from(t)).scalar() or 0
    items = [dict(r) for r in rows]
    groups = Counter(_error_key(r["error"]) for r in items)
    return {"total": total, "items": items, "groups": [{"error": k, "count": v} for k, v in groups.most_common(15)]}


def _error_key(err: str) -> str:
    e = (err or "").strip()
    return e[:140]


# ---------------------------------------------------------------- health checks
CHECKS = {
    "duplicates": ("error", "Duplicate candle timestamps"),
    "unsorted": ("error", "Candles out of time order"),
    "bad_ohlc": ("error", "Impossible OHLC (high below open/close, low above, or price <= 0)"),
    "stale": ("warning", "Latest completed candle missing"),
    "unadjusted_split": ("warning", "Split / bonus issue looks unadjusted"),
    "big_gap": ("warning", "Overnight move above 40 % (an unadjusted split? check the chart)"),
    "missing_sessions": ("info", "NSE sessions without a candle (calendar years only)"),
    "zero_volume": ("info", "Many recent candles with zero / missing volume"),
    "flat_prints": ("info", "Flat zero-volume prints (open = high = low = close)"),
    "short_history": ("info", "Short history (recent listing?)"),
}
GAP_LIMIT = 0.40
ZERO_VOL_SHARE = 0.2


def check_frame(df: pd.DataFrame, interval: str, calendar, threshold: pd.Timestamp | None, actions: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Health findings of one cached candle series (never modifies it)."""
    out: list[dict[str, Any]] = []

    def add(check: str, detail: str, count: int | None = None, dates: list[str] | None = None) -> None:
        out.append({"check": check, "severity": CHECKS[check][0], "detail": detail, "count": count, "dates": dates or []})

    if df is None or df.empty:
        return out
    idx = pd.DatetimeIndex(df.index)
    dup = int(idx.duplicated().sum())
    if dup:
        add("duplicates", f"{dup} duplicated timestamps", dup)
    if not idx.is_monotonic_increasing:
        add("unsorted", "timestamps are not in increasing order")
    o, h, l, c = (df[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close"))
    v = df["volume"].to_numpy(dtype=float)
    with np.errstate(invalid="ignore"):
        bad = (h < np.fmax(o, c) - 1e-9) | (l > np.fmin(o, c) + 1e-9) | (np.fmin(np.fmin(o, h), np.fmin(l, c)) <= 0)
    bad &= ~(np.isnan(o) | np.isnan(h) | np.isnan(l) | np.isnan(c))
    if bad.any():
        add("bad_ohlc", f"{int(bad.sum())} candles", int(bad.sum()), [str(t.date()) for t in idx[bad][:5]])
    if threshold is not None and idx[-1] < threshold:
        add("stale", f"last candle {idx[-1].date()}, expected {threshold.date()}")
    if interval in ("1d", "1wk") and len(c) > 1:
        # (the split check below needs daily candles: a weekly bar mixes both sides of the ex-date)
        prev = c[:-1]
        with np.errstate(divide="ignore", invalid="ignore"):
            jump = np.abs(o[1:] / prev - 1.0)
        big = np.where(jump > GAP_LIMIT)[0]
        if len(big):
            items = sorted(((float(jump[k]), k + 1) for k in big), reverse=True)[:5]
            add("big_gap", ", ".join(f"{idx[k].date()} {o[k] / c[k - 1] - 1:+.0%}" for _, k in items), len(big), [str(idx[k].date()) for _, k in items])
        for a in (actions or []) if interval == "1d" else []:
            factor = a.get("factor")
            ex = a.get("ex_date")
            if not factor or factor <= 1 or not ex:
                continue
            pos = int(idx.searchsorted(pd.Timestamp(ex, tz=IST)))
            if pos <= 0 or pos >= len(c):
                continue
            ratio = c[pos - 1] / o[pos] if o[pos] > 0 else float("nan")
            if np.isfinite(ratio) and abs(ratio / factor - 1.0) < 0.15:
                add("unadjusted_split", f"{a.get('label') or 'split/bonus'} ex {ex}: price fell {1 / ratio - 1:+.0%} (factor {factor:g}) - history not adjusted", 1, [str(ex)])
    if interval == "1d":
        covered = calendar.covered_years
        first_day = idx[0].date()
        last_day = idx[-1].date()
        have = set(idx.date)
        missing: list[date] = []
        d = max(first_day, date(min(covered), 1, 1)) if covered else last_day
        while d <= last_day:
            if d.year in covered and calendar.is_trading_day(d) and d not in have:
                missing.append(d)
            d += timedelta(days=1)
        if missing:
            add("missing_sessions", f"{len(missing)} sessions since {max(first_day, date(min(covered), 1, 1))}", len(missing), [str(x) for x in missing[-5:]])
        tail = v[-250:]
        zero = int(np.sum(np.isnan(tail) | (tail <= 0)))
        if len(tail) >= 50 and zero / len(tail) > ZERO_VOL_SHARE:
            add("zero_volume", f"{zero} of the last {len(tail)} candles", zero)
        flat = (o == h) & (h == l) & (l == c) & (np.isnan(v) | (v <= 0))
        if flat.any():
            add("flat_prints", f"{int(flat.sum())} candles", int(flat.sum()), [str(t.date()) for t in idx[flat][-5:]])
        if len(c) < 60:
            add("short_history", f"{len(c)} daily candles", len(c))
    return out


class HealthChecker:
    def __init__(self, services: "Services"):
        self.s = services
        self.jobs: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def path(self, interval: str) -> Path:
        return self.s.settings.data_dir / f"data_health_{interval}.json"

    def last(self, interval: str) -> dict[str, Any] | None:
        p = self.path(interval)
        if not p.exists():
            return None
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def status(self, interval: str) -> dict[str, Any]:
        return {"job": self.jobs.get(interval) or {"state": "idle"}, "result": self.last(interval)}

    def start(self, interval: str, background: bool = True) -> dict[str, Any]:
        if interval not in INTERVALS:
            raise ValueError(f"unknown interval {interval!r}")
        with self._lock:
            job = self.jobs.get(interval)
            if job and job.get("state") == "running":
                return job
            job = {"state": "running", "interval": interval, "started_at": db.now_ist_iso(), "done": 0, "total": 0}
            self.jobs[interval] = job
        if background:
            threading.Thread(target=self._run, args=(interval, job), name=f"health-{interval}", daemon=True).start()
        else:
            self._run(interval, job)
        return job

    def _run(self, interval: str, job: dict[str, Any]) -> None:
        try:
            res = self.run(interval, job)
            tmp = self.path(interval).with_suffix(".json.tmp")
            tmp.write_text(json.dumps(res, default=str), encoding="utf-8")
            tmp.replace(self.path(interval))
            job.update(state="done", finished_at=db.now_ist_iso())
        except Exception as exc:
            log.exception("data health check %s failed", interval)
            job.update(state="error", error=f"{type(exc).__name__}: {exc}", finished_at=db.now_ist_iso())

    def run(self, interval: str, job: dict[str, Any] | None = None) -> dict[str, Any]:
        s = self.s
        now = now_ist()
        tf = INTERVALS[interval][0]
        threshold = _bar_start_threshold(s.calendar.latest_completed_bar_end(tf, now), tf)
        rows = [r for r in symbol_rows(s, interval, now) if r["state"] in ("ok", "stale")]
        actions_of = getattr(s, "split_actions", None)
        if job is not None:
            job["total"] = len(rows)
        issues: list[dict[str, Any]] = []
        checked = 0
        for n, r in enumerate(rows):
            df = s.store.load_current(r["symbol"], interval)
            if df is not None:
                checked += 1
                acts = actions_of(r["symbol"]) if actions_of else None
                for f in check_frame(df, interval, s.calendar, threshold, acts):
                    issues.append({"symbol": r["symbol"], "company": r["company"], **f})
            if job is not None:
                job["done"] = n + 1
        by_check = Counter(i["check"] for i in issues)
        return {
            "interval": interval,
            "checked_at": db.now_ist_iso(),
            "provider": s.store.provider_name,
            "price_basis": s.store.price_basis,
            "symbols_checked": checked,
            "symbols_with_issues": len({i["symbol"] for i in issues}),
            "checks": [{"check": k, "severity": sev, "label": lab, "symbols": by_check.get(k, 0)} for k, (sev, lab) in CHECKS.items()],
            "issues": issues,
            "split_reference": actions_of is not None,
        }


# ---------------------------------------------------------------- export
def _redact(text: str, secrets: list[str], roots: list[tuple[str, str]]) -> str:
    for sec in secrets:
        if sec:
            text = text.replace(sec, "<redacted>")
    for path, label in roots:
        if path:
            text = text.replace(path, label)
    return text


def _path_roots(paths: list[tuple[Path, str]]) -> list[tuple[str, str]]:
    """Every spelling of a local folder that can appear in the bundle: as is, with
    forward slashes, and JSON-escaped (Windows backslashes are doubled in JSON).
    Longest first, so a folder inside another one keeps its own label."""
    out: dict[str, str] = {}
    for p, label in paths:
        raw = str(p)
        if not raw or raw in (".", "/", "\\"):
            continue
        for v in (raw, Path(p).as_posix(), json.dumps(raw)[1:-1]):
            out.setdefault(v, label)
    return sorted(out.items(), key=lambda x: -len(x[0]))


def _csv(rows: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    if rows:
        w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
        w.writeheader()
        for r in rows:
            w.writerow(r)
    return buf.getvalue()


def log_dir(s: "Services") -> Path:
    return Path(os.environ.get("PAS_LOG_DIR") or (s.settings.backend_dir.parent / "logs"))


def export_zip(s: "Services", max_log_bytes: int = 5_000_000) -> bytes:
    """Debug bundle. Never contains the OpenAlgo API key (removed + scrubbed)."""
    from .api.routes import health_payload

    cfg = s.datasource.config()
    secrets = [cfg["openalgo"].get("api_key") or ""]
    roots = _path_roots(
        [
            (s.settings.cache_dir, "<cache>"),
            (s.settings.data_dir, "<data>"),
            (s.settings.db_path.parent, "<db>"),
            (s.settings.ssl_cache_dir, "<ssl>"),
            (log_dir(s), "<logs>"),
            (s.settings.backend_dir.parent, "<app>"),
            (Path.home(), "<home>"),
        ]
    )
    files: dict[str, str] = {}
    files["README.txt"] = (
        "Indian Price Action Screener - debug bundle\n"
        f"created {db.now_ist_iso()}\n\n"
        "health.json         /api/health (app, database, scheduler, data source)\n"
        "data_status.json    download coverage per interval + other data sets\n"
        "data_health_*.json  last data health check per interval (if run)\n"
        "download_errors.csv last 5000 download errors\n"
        "market_data.csv     cache metadata (one row per stock and interval)\n"
        "scans.csv           last 300 scans\n"
        "recent-log.txt      last log lines of this backend process\n"
        "logs/               log files written by start.bat / start.ps1 (tails)\n\n"
        "The OpenAlgo API key is removed; local folder paths are shortened (<app>, <data>, <cache>, <db>, <ssl>, <logs>, <home>).\n"
        "Contains no drawings, watchlists, notes or labels.\n"
    )
    try:
        files["health.json"] = json.dumps(health_payload(s), indent=2, default=str)
    except Exception as exc:
        files["health.json"] = json.dumps({"error": str(exc)})
    try:
        files["data_status.json"] = json.dumps(coverage(s), indent=2, default=str)
    except Exception as exc:
        files["data_status.json"] = json.dumps({"error": str(exc)})
    for iv in INTERVALS:
        last = s.health.last(iv)
        if last is not None:
            files[f"data_health_{iv}.json"] = json.dumps(last, indent=2, default=str)
    with s.engine.connect() as conn:
        t = db.download_errors
        files["download_errors.csv"] = _csv([dict(r) for r in conn.execute(select(t).order_by(desc(t.c.id)).limit(5000)).mappings()])
        files["market_data.csv"] = _csv([dict(r) for r in conn.execute(select(db.market_data).order_by(db.market_data.c.interval, db.market_data.c.symbol)).mappings()])
        sc = db.scans
        cols = [sc.c.scan_id, sc.c.universe, sc.c.timeframe, sc.c.asof, sc.c.trigger, sc.c.state, sc.c.phase, sc.c.created_at, sc.c.started_at, sc.c.finished_at, sc.c.total_symbols, sc.c.successful_symbols, sc.c.failed_symbols, sc.c.message, sc.c.price_basis, sc.c.config_version]
        files["scans.csv"] = _csv([dict(r) for r in conn.execute(select(*cols).order_by(desc(sc.c.created_at)).limit(300)).mappings()])
    files["recent-log.txt"] = "\n".join(LOG_TAIL.lines) + "\n"
    ld = log_dir(s)
    if ld.is_dir():
        for p in sorted(ld.glob("*.log")):
            try:
                size = p.stat().st_size
                with p.open("rb") as fh:
                    if size > max_log_bytes:
                        fh.seek(size - max_log_bytes)
                    data = fh.read().decode("utf-8", errors="replace")
                files[f"logs/{p.name}"] = data
            except OSError as exc:
                files[f"logs/{p.name}.error.txt"] = str(exc)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, text in files.items():
            zf.writestr(name, _redact(text, secrets, roots))
    return buf.getvalue()
