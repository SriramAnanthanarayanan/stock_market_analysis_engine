"""Delivery % of every NSE stock (docs/delivery.md).

Source: the NSE full equity bhavcopy ``sec_bhavdata_full_DDMMYYYY.csv``
(nsearchives.nseindia.com), the file the F&O OI feature already downloads for its
stock context. It lists, per symbol and series, the traded quantity
(``TTL_TRD_QNTY``), the deliverable quantity (``DELIV_QTY``) and NSE's delivery
percentage (``DELIV_PER``).

* Stored for every EQ / BE / BZ row (not only the scanned universe), so a stock that
  joins the universe later (a new IPO) already has its history. BE / BZ are
  trade-for-trade series: every trade is delivered, so their delivery % is 100 by
  construction (flagged ``t2t``).
* ``-`` in the delivery columns becomes missing, never 0 (nothing manufactured).
* A file whose ``DATE1`` is not the requested session is refused (NSE occasionally
  serves the previous day's file under a new name).
* Raw files are shared with the F&O feature (``<cache>/bhavcopy/eq/``): whichever
  feature downloads a session first, the other reads it from the cache. The F&O
  ingest stores delivery from the file it just loaded (no second download).
* Ratios only use completed sessions; the "previous N sessions" averages exclude the
  session itself.

Display analytics only: no detector, scan, evidence row or confluence score reads it.
"""

from __future__ import annotations

import io
import logging
import math
import os
import threading
import time
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd
from sqlalchemy import delete, insert, select

from . import database as db
from .fno.fetch import FetchError, NseArchiveFetcher, eq_url, raw_path
from .timeutil import IST, now_ist

if TYPE_CHECKING:  # pragma: no cover
    from .services import Services

log = logging.getLogger(__name__)

SERIES = ("EQ", "BE", "BZ")
T2T_SERIES = ("BE", "BZ")
SOURCE = "nse_sec_bhavdata_full"
DEFAULT_AVG_SESSIONS = 20


class DeliveryParseError(ValueError):
    pass


def _to_num(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s.astype(str).str.strip().replace({"-": None, "": None, "nan": None}), errors="coerce")


def parse_delivery(text: str, d: date | None = None) -> pd.DataFrame:
    """symbol, series, close, volume, deliv_qty, deliv_per of the EQ / BE / BZ rows
    (one row per symbol; EQ preferred when a symbol has two series that day)."""
    df = pd.read_csv(io.StringIO(text.lstrip("﻿")), skipinitialspace=True, dtype=str)
    df.columns = df.columns.str.strip()
    need = {"SYMBOL", "SERIES", "TTL_TRD_QNTY", "DELIV_QTY", "DELIV_PER"}
    missing = sorted(need - set(df.columns))
    if missing:
        raise DeliveryParseError(f"equity bhavcopy without {', '.join(missing)} (columns: {list(df.columns[:8])})")
    for c in ("SYMBOL", "SERIES"):
        df[c] = df[c].astype(str).str.strip()
    if d is not None and "DATE1" in df.columns:
        stamps = pd.to_datetime(df["DATE1"].astype(str).str.strip(), format="%d-%b-%Y", errors="coerce").dropna()
        if len(stamps) and stamps.iloc[0].date() != d:
            raise DeliveryParseError(f"the file is for {stamps.iloc[0].date()}, not {d}")
    df = df[df["SERIES"].isin(SERIES)]
    out = pd.DataFrame(
        {
            "symbol": df["SYMBOL"],
            "series": df["SERIES"],
            "close": _to_num(df["CLOSE_PRICE"]) if "CLOSE_PRICE" in df.columns else np.nan,
            "volume": _to_num(df["TTL_TRD_QNTY"]),
            "deliv_qty": _to_num(df["DELIV_QTY"]),
            "deliv_per": _to_num(df["DELIV_PER"]),
        }
    )
    out["_o"] = out["series"].map({s: i for i, s in enumerate(SERIES)})
    out = out.sort_values(["symbol", "_o"]).drop_duplicates("symbol").drop(columns="_o")
    if out.empty:
        raise DeliveryParseError("equity bhavcopy has no EQ / BE / BZ rows")
    return out.reset_index(drop=True)


def _int(v: Any) -> int | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return int(round(x)) if math.isfinite(x) else None


def _flt(v: Any) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def write_session(engine, d: date, df: pd.DataFrame, source: str = SOURCE) -> int:
    t = db.stock_delivery
    iso = d.isoformat()
    rows = [
        {"symbol": r["symbol"], "trade_date": iso, "series": r["series"], "close": _flt(r["close"]), "volume": _int(r["volume"]), "deliv_qty": _int(r["deliv_qty"]), "deliv_per": _flt(r["deliv_per"])}
        for r in df.to_dict("records")
    ]
    with engine.begin() as conn:
        conn.execute(delete(t).where(t.c.trade_date == iso))
        for i in range(0, len(rows), 2000):
            conn.execute(insert(t), rows[i : i + 2000])
    mark_session(engine, d, "ok", rows=len(rows), source=source)
    return len(rows)


def mark_session(engine, d: date, status: str, rows: int = 0, source: str | None = SOURCE, error: str | None = None) -> None:
    t = db.delivery_sessions
    values = {"status": status, "rows": rows, "source": source, "fetched_at": db.now_ist_iso(), "error": error}
    with engine.begin() as conn:
        if conn.execute(select(t.c.trade_date).where(t.c.trade_date == d.isoformat())).first():
            conn.execute(t.update().where(t.c.trade_date == d.isoformat()).values(**values))
        else:
            conn.execute(t.insert().values(trade_date=d.isoformat(), **values))


def sessions(engine) -> dict[str, dict[str, Any]]:
    t = db.delivery_sessions
    with engine.connect() as conn:
        return {r["trade_date"]: dict(r) for r in conn.execute(select(t)).mappings()}


def load(engine, symbols: list[str] | None = None, dates: list[str] | None = None, since: str | None = None, until: str | None = None) -> pd.DataFrame:
    t = db.stock_delivery
    q = select(t)
    if symbols is not None:
        q = q.where(t.c.symbol.in_(symbols))
    if dates is not None:
        q = q.where(t.c.trade_date.in_(dates))
    if since is not None:
        q = q.where(t.c.trade_date >= since)
    if until is not None:
        q = q.where(t.c.trade_date <= until)
    with engine.connect() as conn:
        rows = conn.execute(q.order_by(t.c.symbol, t.c.trade_date)).mappings().all()
    cols = ["symbol", "trade_date", "series", "close", "volume", "deliv_qty", "deliv_per"]
    return pd.DataFrame([dict(r) for r in rows], columns=cols)


def bar_time(d: date) -> int:
    """Daily bar start (09:15 IST) as Unix seconds, the chart's time axis."""
    return int(datetime(d.year, d.month, d.day, 9, 15, tzinfo=IST).timestamp())


def weekly(rows: pd.DataFrame, last_complete: date, calendar) -> list[dict[str, Any]]:
    """Weekly delivery % = sum(deliverable) / sum(traded) of the week's sessions that
    have both (Monday 09:15 IST label, like the weekly candles)."""
    if rows.empty:
        return []
    df = rows.copy()
    df["d"] = pd.to_datetime(df["trade_date"]).dt.date
    df["monday"] = df["d"].map(lambda x: x - timedelta(days=x.weekday()))
    out = []
    for monday, g in df.groupby("monday", sort=True):
        both = g.dropna(subset=["volume", "deliv_qty"])
        both = both[both["volume"] > 0]
        vol = float(both["volume"].sum()) if len(both) else 0.0
        dq = float(both["deliv_qty"].sum()) if len(both) else 0.0
        last_day = calendar.week_last_trading_day(monday)
        out.append(
            {
                "t": bar_time(monday),
                "week": monday.isoformat(),
                "deliv_per": round(100.0 * dq / vol, 2) if vol > 0 else None,
                "deliv_qty": int(dq) if len(both) else None,
                "volume": int(vol) if len(both) else None,
                "sessions": int(len(both)),
                "complete": bool(last_day is not None and last_day <= last_complete),
                "t2t": bool(g["series"].isin(T2T_SERIES).any()),
            }
        )
    return out


class DeliveryService:
    def __init__(self, services: "Services", fetcher: NseArchiveFetcher | None = None):
        self.s = services
        self.engine = services.engine
        self.fetcher = fetcher or NseArchiveFetcher()
        self.raw_root = services.settings.cache_dir / "bhavcopy"
        self.backfill_sessions = int(os.environ.get("PAS_DELIVERY_BACKFILL_SESSIONS", "260"))
        self.recent_retry_days = 5  # missing files of the last N calendar days are retried (publication delay)
        self.job: dict[str, Any] = {"state": "idle"}
        self._lock = threading.Lock()

    # ------------------------------------------------------------ sessions
    def latest_session(self, now: datetime | None = None) -> date:
        return self.s.calendar.latest_completed_bar_end("1d", now or now_ist()).date()

    def target_sessions(self, n: int, end: date) -> list[date]:
        cal = self.s.calendar
        d = end if cal.is_trading_day(end) else cal.previous_trading_day(end)
        out: list[date] = []
        while len(out) < max(1, n):
            out.append(d)
            d = cal.previous_trading_day(d)
        return sorted(out)

    def _recent(self, d: date) -> bool:
        return (now_ist().date() - d).days <= self.recent_retry_days

    def needs(self, d: date, known: dict[str, dict[str, Any]] | None = None) -> bool:
        row = (known if known is not None else sessions(self.engine)).get(d.isoformat())
        if row is None:
            return True
        if row["status"] == "ok":
            return False
        return self._recent(d)  # missing / error: NSE may still publish or fix the file

    # ------------------------------------------------------------ ingest
    def store_text(self, d: date, text: str, source: str = SOURCE) -> int:
        return write_session(self.engine, d, parse_delivery(text, d), source)

    def _load_text(self, d: date, network: bool) -> str | None:
        p = raw_path(self.raw_root, "eq", d)
        if p.exists():
            return p.read_bytes().decode("utf-8-sig", errors="replace")
        if not network:
            return None
        body = self.fetcher.get(eq_url(d), "csv")
        if body is None:
            return None
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(body)
        return body.decode("utf-8-sig", errors="replace")

    def ingest(self, d: date, network: bool | None = None) -> str:
        """Store one session: ok / pending (not published yet) / missing / error."""
        network = self.s.settings.network_enabled if network is None else network
        text = self._load_text(d, network)
        if text is None:
            if self._recent(d):
                return "pending"
            mark_session(self.engine, d, "missing", error="NSE has no equity bhavcopy for this date")
            return "missing"
        try:
            self.store_text(d, text)
        except (DeliveryParseError, ValueError) as exc:
            mark_session(self.engine, d, "error", error=str(exc))
            return "error"
        return "ok"

    def start_update(self, background: bool = True, sessions_n: int | None = None, trigger: str = "manual") -> dict[str, Any]:
        with self._lock:
            if self.job.get("state") == "running":
                return dict(self.job)
            self.job = {"state": "running", "trigger": trigger, "started_at": db.now_ist_iso(), "done": 0, "total": 0, "stored": 0, "errors": []}
            job = self.job

        def run() -> None:
            try:
                job.update(self._update(sessions_n or self.backfill_sessions, job))
                job.update(state="done", finished_at=db.now_ist_iso())
            except Exception as exc:
                log.exception("delivery update failed")
                job.update(state="error", error=f"{type(exc).__name__}: {exc}", finished_at=db.now_ist_iso())

        if background:
            threading.Thread(target=run, name="delivery-update", daemon=True).start()
        else:
            run()
        return dict(self.job)

    def _wait_for_fno(self, job: dict[str, Any], max_wait_s: float = 1800.0) -> None:
        """The F&O update downloads the same equity files: let it finish first so its
        files are read from the cache instead of downloaded twice."""
        fno = getattr(self.s, "fno", None)
        t0 = time.time()
        while fno is not None and fno.job.get("state") == "running" and time.time() - t0 < max_wait_s:
            job["progress"] = "waiting for the F&O bhavcopy update (same files)"
            time.sleep(2.0)

    def _update(self, n: int, job: dict[str, Any]) -> dict[str, Any]:
        network = self.s.settings.network_enabled
        self._wait_for_fno(job)
        known = sessions(self.engine)
        todo = [d for d in reversed(self.target_sessions(n, self.latest_session())) if self.needs(d, known)]  # newest first
        job.update(total=len(todo), done=0)
        fails = 0
        counts: dict[str, int] = {}
        for i, d in enumerate(todo):
            job["progress"] = f"{d.isoformat()} ({i + 1}/{len(todo)})"
            try:
                res = self.ingest(d, network)
                counts[res] = counts.get(res, 0) + 1
                if res == "error":
                    job["errors"].append(f"{d}: {sessions(self.engine).get(d.isoformat(), {}).get('error') or 'parse error'}")
                fails = 0
            except FetchError as exc:
                fails += 1
                job["errors"].append(f"{d}: {exc}")
                if fails >= 3:
                    raise FetchError(f"NSE archives unreachable ({fails} sessions in a row failed); last: {exc}") from exc
            job["done"] = i + 1
            job["stored"] = counts.get("ok", 0)
        job.pop("progress", None)
        return {"counts": counts}

    def scheduled_refresh(self) -> str:
        """Evening job (after the F&O one): store the latest session once NSE publishes it."""
        if self.job.get("state") == "running":
            return "busy"
        latest = self.latest_session()
        if not self.needs(latest):
            return f"delivery {latest} stored"
        self.start_update(sessions_n=10, trigger="schedule")
        return f"delivery update started for {latest}"

    # ------------------------------------------------------------ reads
    def status(self) -> dict[str, Any]:
        known = sessions(self.engine)
        ok = sorted(k for k, v in known.items() if v["status"] == "ok")
        latest = self.latest_session()
        targets = self.target_sessions(self.backfill_sessions, latest)
        missing_recent = [d.isoformat() for d in targets[-10:] if self.needs(d, known)]
        return {
            "sessions": len(ok),
            "first": ok[0] if ok else None,
            "last": ok[-1] if ok else None,
            "latest_session": latest.isoformat(),
            "pending": missing_recent,
            "not_published": sum(1 for v in known.values() if v["status"] == "missing"),
            "errors": [{"date": k, "error": v["error"]} for k, v in sorted(known.items()) if v["status"] == "error"][-10:],
            "backfill_sessions": self.backfill_sessions,
            "job": dict(self.job),
            "network_enabled": self.s.settings.network_enabled,
        }

    def dataset_row(self) -> dict[str, Any]:
        st = self.status()
        lag = None
        if st["last"]:
            lag = sum(1 for d in self.target_sessions(30, date.fromisoformat(st["latest_session"])) if d.isoformat() > st["last"])
        today = st["latest_session"] == now_ist().date().isoformat()
        fresh = lag == 0 or (lag == 1 and today)  # NSE publishes the day's file in the evening
        state = "running" if st["job"].get("state") == "running" else ("missing" if not st["sessions"] else ("ok" if fresh else "stale"))
        detail = f"{st['sessions']} sessions" + (f", {st['first']} to {st['last']}" if st["last"] else "")
        if lag:
            detail += f"; {st['latest_session']} not stored yet" + (" (NSE publishes it in the evening)" if fresh else f" ({lag} sessions behind)")
        return {"key": "delivery", "name": "NSE delivery % (equity bhavcopy)", "status": state, "detail": detail, "updated": st["last"], "job": st["job"]}

    def _last_complete(self) -> date:
        return self.latest_session()

    def series(self, symbol: str, timeframe: str = "1d", avg_sessions: int = DEFAULT_AVG_SESSIONS) -> dict[str, Any]:
        last = self._last_complete()
        rows = load(self.engine, [symbol], until=last.isoformat())
        if timeframe == "1w":
            pts = weekly(rows, last, self.s.calendar)
            return {"symbol": symbol, "timeframe": "1w", "points": pts, "first": rows["trade_date"].iloc[0] if len(rows) else None, "last": rows["trade_date"].iloc[-1] if len(rows) else None}
        pts = []
        dp = rows["deliv_per"].astype(float).to_numpy() if len(rows) else np.array([])
        for i, r in enumerate(rows.to_dict("records")):
            prev = dp[max(0, i - avg_sessions) : i]
            prev = prev[np.isfinite(prev)]
            pts.append(
                {
                    "t": bar_time(date.fromisoformat(r["trade_date"])),
                    "date": r["trade_date"],
                    "deliv_per": _flt(r["deliv_per"]),
                    "deliv_qty": _int(r["deliv_qty"]),
                    "volume": _int(r["volume"]),
                    "avg_prev": round(float(prev.mean()), 2) if len(prev) >= max(1, avg_sessions // 2) else None,
                    "t2t": r["series"] in T2T_SERIES,
                }
            )
        return {"symbol": symbol, "timeframe": "1d", "avg_sessions": avg_sessions, "points": pts, "first": pts[0]["date"] if pts else None, "last": pts[-1]["date"] if pts else None}

    def screen(self, universe: str = "all", avg_sessions: int = DEFAULT_AVG_SESSIONS) -> dict[str, Any]:
        """Latest stored session for every universe stock: delivery %, its average over the
        previous sessions, the deliverable quantity / volume versus their averages."""
        last = self._last_complete()
        known = sessions(self.engine)
        ok = sorted(k for k, v in known.items() if v["status"] == "ok" and k <= last.isoformat())
        if not ok:
            return {"asof": None, "items": [], "sessions": 0, "avg_sessions": avg_sessions, "universe": universe}
        window = ok[-(avg_sessions + 1) :]
        asof = window[-1]
        members = self.s.universe.members(universe, None).stocks
        names = {m.symbol: m.company for m in members}
        df = load(self.engine, list(names), dates=window)
        items = []
        for sym, g in df.groupby("symbol", sort=False):
            g = g.sort_values("trade_date")
            today = g[g["trade_date"] == asof]
            if today.empty:
                continue
            t = today.iloc[0]
            prev = g[g["trade_date"] < asof]

            def mean(col: str) -> float | None:
                v = pd.to_numeric(prev[col], errors="coerce").dropna()
                return float(v.mean()) if len(v) >= max(1, avg_sessions // 2) else None

            avg_dp, avg_dq, avg_vol = mean("deliv_per"), mean("deliv_qty"), mean("volume")
            last5 = g.tail(5).dropna(subset=["volume", "deliv_qty"])
            v5 = float(last5["volume"].sum())
            pc = prev.iloc[-1]["close"] if len(prev) and len(window) > 1 and prev.iloc[-1]["trade_date"] == window[-2] else None
            dp, dq, vol, close = _flt(t["deliv_per"]), _flt(t["deliv_qty"]), _flt(t["volume"]), _flt(t["close"])
            items.append(
                {
                    "symbol": sym,
                    "company": names.get(sym),
                    "series": t["series"],
                    "t2t": t["series"] in T2T_SERIES,
                    "close": close,
                    "change_pct": (close / float(pc) - 1.0) * 100.0 if close and pc and _flt(pc) else None,
                    "volume": _int(vol),
                    "deliv_qty": _int(dq),
                    "deliv_per": dp,
                    "avg_deliv_per": round(avg_dp, 2) if avg_dp is not None else None,
                    "deliv_per_change": round(dp - avg_dp, 2) if dp is not None and avg_dp is not None else None,
                    "deliv_qty_ratio": round(dq / avg_dq, 2) if dq is not None and avg_dq else None,
                    "volume_ratio": round(vol / avg_vol, 2) if vol is not None and avg_vol else None,
                    "deliv_per_5d": round(100.0 * float(last5["deliv_qty"].sum()) / v5, 2) if v5 > 0 else None,
                    "history": int(len(prev)),
                }
            )
        have = {x["symbol"] for x in items}
        missing = sum(1 for m in names if m not in have)
        return {"asof": asof, "items": items, "sessions": len(ok), "avg_sessions": avg_sessions, "universe": universe, "members": len(names), "without_row": missing}
