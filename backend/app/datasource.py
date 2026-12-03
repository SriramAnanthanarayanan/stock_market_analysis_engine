"""Data source: Yahoo Finance (default, educational use) or the user's broker via OpenAlgo.

Settings live in ``app_settings`` (key ``data_source``). The OpenAlgo API key is
stored in the local database only, never logged and never returned by the API
(masked). Switching the source:

1. refuses while a scan runs (the switch waits for running downloads anyway);
2. for OpenAlgo, runs the connection test first (ping + a daily history request);
3. saves the outgoing source's cache metadata rows (``market_data_saved``) and
   restores the incoming source's rows whose candle files still exist - each
   source keeps its candle files in its own folder (``cache/ohlcv`` for Yahoo,
   ``cache/ohlcv_openalgo`` for the broker), so nothing is overwritten and the two
   are never mixed in one series (separate price-basis tags as well);
4. swaps the provider in place (every holder of ``Services.market_data`` sees it);
5. starts the startup scan sequence in the background: the scheduler rescans
   because the price basis changed, which downloads the new source's candles.

Index intraday candles (verified Yahoo tickers) and IPO split factors keep using
Yahoo whatever the active source is (``Services.yahoo_market`` /
``Services.yahoo_provider``); official index history comes from NSE.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from . import database as db
from .providers.base import PRICE_BASIS_LABELS, MarketDataProvider
from .providers.openalgo import (
    DEFAULT_HOST,
    OpenAlgoClient,
    OpenAlgoError,
    OpenAlgoProvider,
    Transport,
    frame_from_rows,
    mask_key,
    validate_host,
)
from .timeutil import now_ist

if TYPE_CHECKING:
    from .services import Services

log = logging.getLogger(__name__)

SETTINGS_KEY = "data_source"
SOURCES = ("yahoo", "openalgo")
TEST_SYMBOL = "SBIN"
CONNECTION_TTL_S = 60

YAHOO_DISCLAIMER = (
    "Educational use only: market data comes from Yahoo Finance - unofficial, possibly delayed, incomplete or revised, "
    "and licensed for personal, non-commercial use. Connect your own broker through OpenAlgo (Data source page) to "
    "analyse your broker's data."
)
BROKER_NOTE = (
    "Candles come from your broker through your own OpenAlgo server. Split / bonus adjustment is as supplied by the "
    "broker (ASSUMPTION: adjusted like TradingView; the Data health check flags series that look unadjusted)."
)


class DataSourceError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


def _defaults() -> dict[str, Any]:
    return {
        "active": "yahoo",
        "activated_at": None,
        "openalgo": {
            "host": DEFAULT_HOST,
            "api_key": None,
            "exchange": "NSE",
            "source": "api",  # api = broker; db = OpenAlgo's own Historify database
            "min_interval_s": 0.34,  # ASSUMPTION: ~3 requests/s, the strictest common broker history limit
            "verified_at": None,
            "broker": None,
            "intervals": None,
            "last_test": None,
        },
    }


def read_setting(engine, key: str) -> Any:
    with engine.connect() as conn:
        row = conn.execute(select(db.app_settings.c.value_json).where(db.app_settings.c.key == key)).first()
    return db.loads(row[0]) if row else None


def write_setting(engine, key: str, value: Any) -> None:
    stmt = sqlite_insert(db.app_settings).values(key=key, value_json=db.dumps(value), updated_at=db.now_ist_iso())
    stmt = stmt.on_conflict_do_update(index_elements=["key"], set_={"value_json": stmt.excluded.value_json, "updated_at": stmt.excluded.updated_at})
    with engine.begin() as conn:
        conn.execute(stmt)


def save_cache_rows(engine, provider_name: str) -> int:
    """Copy the provider's ``market_data`` rows into ``market_data_saved`` (replacing older copies)."""
    t = db.market_data
    with engine.begin() as conn:
        rows = conn.execute(select(t).where((t.c.provider == provider_name) & (t.c.interval.in_(("1h", "1d", "1wk"))))).mappings().all()
        if not rows:
            return 0
        conn.execute(delete(db.market_data_saved).where(db.market_data_saved.c.provider == provider_name))
        now = db.now_ist_iso()
        conn.execute(
            db.market_data_saved.insert(),
            [{"provider": provider_name, "symbol": r["symbol"], "interval": r["interval"], "row_json": db.dumps(dict(r)), "saved_at": now} for r in rows],
        )
    return len(rows)


def restore_cache_rows(engine, provider_name: str, path_of: Callable[[str, str], Path]) -> int:
    """Put the provider's saved rows back where the current row belongs to another
    provider (or is missing) and the candle file still exists in the provider's folder."""
    t = db.market_data
    restored = 0
    with engine.begin() as conn:
        saved = conn.execute(select(db.market_data_saved).where(db.market_data_saved.c.provider == provider_name)).mappings().all()
        current = {(r["symbol"], r["interval"]): r["provider"] for r in conn.execute(select(t.c.symbol, t.c.interval, t.c.provider)).mappings()}
        for s in saved:
            key = (s["symbol"], s["interval"])
            if current.get(key) == provider_name:
                continue  # still this provider's row (e.g. kept up to date meanwhile)
            row = db.loads(s["row_json"]) or {}
            fp = path_of(s["symbol"], s["interval"])
            if row.get("status") != "ok" or not fp.exists():
                continue
            values = {c.name: row.get(c.name) for c in t.columns}
            values["file_path"] = str(fp)
            stmt = sqlite_insert(t).values(**values)
            stmt = stmt.on_conflict_do_update(index_elements=["symbol", "interval"], set_={k: v for k, v in values.items() if k not in ("symbol", "interval")})
            conn.execute(stmt)
            restored += 1
    return restored


class DataSourceManager:
    def __init__(self, services: "Services"):
        self.s = services
        self._lock = threading.Lock()
        # Tests (and the offline demo) inject a fake OpenAlgo server here.
        self.transport_factory: Callable[[], Transport] | None = None
        self._conn: dict[str, Any] | None = None
        self._conn_at = 0.0
        self.switch_info: dict[str, Any] = {"state": "idle"}

    # ------------------------------------------------------------ storage
    def config(self) -> dict[str, Any]:
        cfg = _defaults()
        try:
            stored = read_setting(self.s.engine, SETTINGS_KEY) or {}
        except Exception:  # table missing before the first migration
            stored = {}
        cfg.update({k: v for k, v in stored.items() if k != "openalgo"})
        cfg["openalgo"].update(stored.get("openalgo") or {})
        if cfg.get("active") not in SOURCES:
            cfg["active"] = "yahoo"
        return cfg

    def _save(self, cfg: dict[str, Any]) -> None:
        write_setting(self.s.engine, SETTINGS_KEY, cfg)

    def active(self) -> str:
        return "openalgo" if self.s.provider.name == OpenAlgoProvider.name else "yahoo"

    def _transport(self) -> Transport | None:
        return self.transport_factory() if self.transport_factory else None

    def _client(self, oa: dict[str, Any], *, quick: bool = False) -> OpenAlgoClient:
        if quick:
            return OpenAlgoClient(oa["host"], oa["api_key"], transport=self._transport(), timeout_s=8.0, min_interval_s=0.0, max_attempts=1)
        return OpenAlgoClient(
            oa["host"],
            oa["api_key"],
            transport=self._transport(),
            timeout_s=60.0,
            min_interval_s=float(oa.get("min_interval_s") or 0.0),
            max_attempts=self.s.settings.download_max_attempts,
            backoff_base_s=self.s.settings.download_backoff_base_s,
        )

    def make_provider(self, oa: dict[str, Any]) -> OpenAlgoProvider:
        store = self.s.store

        def daily_cache(sym: str):
            # weekly candles are aggregated from this provider's cached daily candles
            if store.provider_name != OpenAlgoProvider.name:
                return None
            return store.load_current(sym, "1d")

        prov = OpenAlgoProvider(self._client(oa), exchange=oa.get("exchange") or "NSE", source=oa.get("source") or "api", daily_cache=daily_cache)
        prov.broker = oa.get("broker")
        return prov

    # ------------------------------------------------------------ public view
    def public(self, check: bool = True) -> dict[str, Any]:
        cfg = self.config()
        oa = dict(cfg["openalgo"])
        key = oa.pop("api_key", None)
        oa["api_key_set"] = bool(key)
        oa["api_key_masked"] = mask_key(key)
        active = self.active()
        prov = self.s.provider
        out = {
            "active": active,
            "provider": prov.name,
            "price_basis": prov.price_basis,
            "price_basis_label": PRICE_BASIS_LABELS.get(prov.price_basis, prov.price_basis),
            "cache_folder": str(self.s.store.root),
            "educational_use": active == "yahoo",
            "disclaimer": YAHOO_DISCLAIMER if active == "yahoo" else BROKER_NOTE,
            "activated_at": cfg.get("activated_at"),
            "openalgo": oa,
            "yahoo": {
                "name": "Yahoo Finance",
                "note": "Default. Unofficial data via yfinance; daily / weekly history back to 1996, hourly ~730 days.",
            },
            "connection": self.connection() if (check and active == "openalgo") else None,
            "switch": self.switch_info,
            "scans_running": len(self.s.scans.active()),
            "last_download_error": self.s.market_data.last_error,
            "last_download_success": self.s.market_data.last_success_at,
        }
        return out

    def connection(self, force: bool = False) -> dict[str, Any]:
        """Cached live check of the broker session (ping) for the header banner."""
        if self.active() != "openalgo":
            return {"state": "not_used"}
        if not force and self._conn is not None and time.monotonic() - self._conn_at < CONNECTION_TTL_S:
            return self._conn
        oa = self.config()["openalgo"]
        res: dict[str, Any] = {"checked_at": db.now_ist_iso(), "host": oa.get("host")}
        if not oa.get("api_key"):
            res.update(state="not_configured", message="no OpenAlgo API key saved")
        else:
            try:
                pong = self._client(oa, quick=True).ping(timeout_s=5.0)
                res.update(state="connected", broker=pong.get("broker"), message=pong.get("message"))
            except OpenAlgoError as exc:
                res.update(state="auth_error" if exc.kind == "auth" else "unreachable", message=str(exc))
        self._conn, self._conn_at = res, time.monotonic()
        return res

    # ------------------------------------------------------------ settings
    def update_openalgo(
        self,
        host: str | None = None,
        api_key: str | None = None,
        exchange: str | None = None,
        source: str | None = None,
        min_interval_s: float | None = None,
        clear_key: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            cfg = self.config()
            oa = cfg["openalgo"]
            changed_conn = False
            if host is not None:
                try:
                    h = validate_host(host)
                except ValueError as exc:
                    raise DataSourceError(422, str(exc))
                changed_conn |= h != oa.get("host")
                oa["host"] = h
            if clear_key:
                if self.active() == "openalgo":
                    raise DataSourceError(409, "switch the data source back to Yahoo before removing the OpenAlgo API key")
                oa["api_key"] = None
                changed_conn = True
            elif api_key is not None and api_key.strip():
                k = api_key.strip()
                if len(k) > 512 or any(c.isspace() for c in k):
                    raise DataSourceError(422, "the API key looks malformed (spaces or too long)")
                changed_conn |= k != oa.get("api_key")
                oa["api_key"] = k
            if exchange is not None:
                if exchange not in ("NSE",):
                    raise DataSourceError(422, "only NSE equities are supported")
                oa["exchange"] = exchange
            if source is not None:
                if source not in ("api", "db"):
                    raise DataSourceError(422, "source must be 'api' (broker) or 'db' (OpenAlgo Historify database)")
                oa["source"] = source
            if min_interval_s is not None:
                if not 0.0 <= float(min_interval_s) <= 10.0:
                    raise DataSourceError(422, "min_interval_s must be between 0 and 10 seconds")
                oa["min_interval_s"] = float(min_interval_s)
            if changed_conn:
                oa.update(verified_at=None, broker=None, intervals=None, last_test=None)
            self._save(cfg)
            if self.active() == "openalgo":
                if changed_conn:
                    # new address / key for the running source: rebuild its client
                    self.s.apply_provider(self.make_provider(oa), reset_failures=False)
                else:
                    prov = self.s.provider
                    prov.source = oa["source"]
                    prov.client.min_interval_s = float(oa["min_interval_s"])
            self._conn = None
        return self.public(check=False)

    # ------------------------------------------------------------ test
    def test_openalgo(self, host: str | None = None, api_key: str | None = None, symbol: str | None = None) -> dict[str, Any]:
        cfg = self.config()
        saved = cfg["openalgo"]
        oa = dict(saved)
        try:
            oa["host"] = validate_host(host) if host else saved["host"]
        except ValueError as exc:
            raise DataSourceError(422, str(exc))
        if api_key and api_key.strip():
            oa["api_key"] = api_key.strip()
        if not oa.get("api_key"):
            raise DataSourceError(422, "enter the OpenAlgo API key first (OpenAlgo > API Key)")
        sym = (symbol or self._test_symbol()).strip().upper()
        client = self._client(oa, quick=True)
        steps: list[dict[str, Any]] = []
        out: dict[str, Any] = {"ok": False, "host": oa["host"], "checked_at": db.now_ist_iso(), "symbol": sym, "steps": steps}
        t0 = time.monotonic()
        try:
            pong = client.ping()
            out["broker"] = pong.get("broker")
            steps.append({"step": "ping", "ok": True, "detail": f"logged in to {pong.get('broker') or 'the broker'}"})
            try:
                iv = client.intervals()
                out["intervals"] = iv
                hours = iv.get("hours") or []
                days = iv.get("days") or []
                out["supports"] = {"1d": ("D" in days) or not days, "1h": "1h" in hours}
                steps.append({"step": "intervals", "ok": True, "detail": ", ".join(f"{k}: {' '.join(v)}" for k, v in iv.items() if v) or "none listed"})
            except OpenAlgoError as exc:
                steps.append({"step": "intervals", "ok": False, "detail": str(exc)})
            today = now_ist().date()
            ex, src = oa.get("exchange") or "NSE", oa.get("source") or "api"
            frame = frame_from_rows(client.history(sym, ex, "D", today - timedelta(days=20), today, src), daily=True)
            if frame.empty:  # nothing recent: is there older data at all?
                frame = frame_from_rows(client.history(sym, ex, "D", today - timedelta(days=180), today, src), daily=True)
            if frame.empty:
                steps.append({"step": "history", "ok": False, "detail": f"no daily candles for {sym} in the last 180 days"})
                out["error"] = f"the broker returned no daily candles for {sym}"
                out["error_kind"] = "no_data"
            else:
                last = frame.iloc[-1]
                last_day = frame.index[-1].date()
                age = (today - last_day).days
                out["sample"] = {"bars": int(len(frame)), "first": frame.index[0].date().isoformat(), "last": last_day.isoformat(), "last_close": float(last["close"]), "last_volume": None if last["volume"] != last["volume"] else float(last["volume"]), "age_days": age}
                detail = f"{len(frame)} daily candles of {sym}, last {last_day.isoformat()} close {float(last['close']):.2f}"
                if age > 7:
                    detail += f" - the latest candle is {age} days old (stale source?)"
                    out["warning"] = f"latest {sym} candle is {age} days old"
                steps.append({"step": "history", "ok": True, "detail": detail})
                out["ok"] = True
        except OpenAlgoError as exc:
            out["error"] = str(exc)
            out["error_kind"] = exc.kind
            steps.append({"step": "ping" if not steps else "history", "ok": False, "detail": str(exc)})
        out["latency_ms"] = int((time.monotonic() - t0) * 1000)
        with self._lock:
            cfg = self.config()
            cur = cfg["openalgo"]
            if cur.get("host") == oa["host"] and cur.get("api_key") == oa["api_key"]:
                cur["last_test"] = {k: v for k, v in out.items() if k != "steps"} | {"steps": steps}
                if out["ok"]:
                    cur.update(verified_at=out["checked_at"], broker=out.get("broker"), intervals=out.get("intervals"))
                self._save(cfg)
        return out

    def _test_symbol(self) -> str:
        """SBIN (always in NIFTY 500), else the first stock of the universe."""
        t = db.stocks
        with self.s.engine.connect() as conn:
            if conn.execute(select(t.c.symbol).where(t.c.symbol == TEST_SYMBOL)).first():
                return TEST_SYMBOL
            row = conn.execute(select(t.c.symbol).where(t.c.in_nifty500 == 1).order_by(t.c.symbol)).first()
        return row[0] if row else TEST_SYMBOL

    # ------------------------------------------------------------ switching
    def activate(self, source: str) -> dict[str, Any]:
        if source not in SOURCES:
            raise DataSourceError(422, f"unknown data source {source!r} (yahoo | openalgo)")
        with self._lock:
            if source == self.active():
                return self.public(check=False)
            running = self.s.scans.active()
            if running:
                raise DataSourceError(409, f"{len(running)} scan(s) running - switch the data source when they finish")
        if source == "openalgo":
            cfg = self.config()
            if not cfg["openalgo"].get("api_key"):
                raise DataSourceError(422, "save the OpenAlgo host and API key first")
            test = self.test_openalgo()
            if not test["ok"]:
                raise DataSourceError(409, f"connection test failed: {test.get('error') or 'see the test steps'}")
        with self._lock:
            cfg = self.config()
            new: MarketDataProvider = self.make_provider(cfg["openalgo"]) if source == "openalgo" else self.s.yahoo_provider
            old = self.s.provider
            self.switch_info = {"state": "switching", "from": old.name, "to": new.name, "started_at": db.now_ist_iso()}
            saved = save_cache_rows(self.s.engine, old.name)
            self.s.apply_provider(new, reset_failures=True)
            restored = restore_cache_rows(self.s.engine, new.name, self.s.store.path)
            cfg["active"] = source
            cfg["activated_at"] = db.now_ist_iso()
            self._save(cfg)
            self._conn = None
            self.switch_info = {
                "state": "switched",
                "from": old.name,
                "to": new.name,
                "at": cfg["activated_at"],
                "saved_rows": saved,
                "restored_rows": restored,
                "rescan": bool(self.s.scheduler is not None and self.s.settings.network_enabled),
            }
        log.info("data source switched %s -> %s (%s cache rows saved, %s restored)", old.name, new.name, saved, restored)
        self._rescan()
        return self.public(check=False)

    def _rescan(self) -> None:
        sched = self.s.scheduler
        if sched is None or not self.s.settings.network_enabled:
            return
        threading.Thread(target=sched.startup_scans, kwargs={"trigger": "data_source"}, name="datasource-rescan", daemon=True).start()

    def restore_on_startup(self) -> None:
        """Re-activate the saved source after a restart (no cache rows are moved)."""
        cfg = self.config()
        if cfg.get("active") != "openalgo" or self.active() == "openalgo":
            return
        if not cfg["openalgo"].get("api_key"):
            log.warning("data source OpenAlgo selected but no API key saved; staying on Yahoo")
            return
        self.s.apply_provider(self.make_provider(cfg["openalgo"]), reset_failures=False)
        log.info("data source: OpenAlgo (%s) restored from settings", cfg["openalgo"].get("host"))

