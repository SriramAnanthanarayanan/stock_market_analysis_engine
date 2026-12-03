"""OpenAlgo broker data provider (the user's own broker as the candle source).

OpenAlgo (https://openalgo.in) is a self-hosted bridge to many Indian brokers that
the user installs and logs in to. This app only calls its documented REST API;
no OpenAlgo code is bundled:

* ``POST {host}/api/v1/ping``      ``{apikey}`` -> ``{"status":"success","data":{"broker":..,"message":"pong"}}``
* ``POST {host}/api/v1/intervals`` ``{apikey}`` -> intervals the logged-in broker serves
* ``POST {host}/api/v1/history``   ``{apikey, symbol, exchange, interval, start_date, end_date, source}``
  -> ``{"status":"success","data":[{"timestamp": <epoch s>, "open", "high", "low", "close", "volume", "oi"}]}``

HTTP 403 = unknown API key or a logged-out broker session (broker tokens expire
daily: the user logs in to the broker in OpenAlgo again). HTTP 400 = a request
the server or broker refused (unknown symbol, unsupported interval, date range too
long). HTTP 404 = no data (``source="db"``). HTTP 429 = rate limited.

What this provider does with it:

* Daily candles: interval ``D``, full history walked backwards in date chunks
  until two consecutive chunks return nothing (or the NSE start date). A chunk
  the broker refuses (HTTP 400, not a symbol error) is halved and retried, and
  the smaller size is remembered: brokers limit the range of one request
  differently. The next chunk ends just before the oldest candle received, so a
  broker that silently returns only the latest part of a range leaves no gap.
* Weekly candles are aggregated from the daily candles (not every broker serves
  weekly bars, and brokers anchor them differently): week = Monday 09:15 IST,
  open = first, high = max, low = min, close = last, volume = sum of the known
  daily volumes. A full weekly download reuses the cached daily candles of this
  provider and fetches only what is newer.
* Hourly candles: interval ``1h``, 2 years back on the first download (like
  Yahoo's cap); the cache keeps growing through incremental refreshes.
* Timestamps: epoch seconds -> IST. Daily bars are stamped 09:15 IST of their
  IST date whatever convention the broker uses (midnight UTC / IST, open time).
* ``adj_close`` is not available from brokers: it is left missing (never
  guessed); return calculations fall back to raw closes, as for any cache
  without adjusted closes.
* Requests are sequential and throttled (``min_interval_s``); 429 / 5xx /
  connection errors are retried with backoff. A 403 or an unreachable server
  stops the whole batch at once (every further request would fail the same way).
* The API key is never logged and never part of an error message.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any
from urllib.parse import urlparse

import numpy as np
import pandas as pd

from ..timeutil import IST, now_ist
from .base import ADJ_CLOSE, OHLCV_COLUMNS, PRICE_BASIS_BROKER, FetchResult, MarketDataProvider

log = logging.getLogger(__name__)

DEFAULT_HOST = "http://127.0.0.1:5000"
NSE_START = date(1994, 11, 3)  # NSE equity trading began; no older daily candle exists
_SESSION_START = pd.Timedelta(hours=9, minutes=15)
_OA_INTERVAL = {"1d": "D", "1h": "1h"}

# (url, json payload, timeout seconds) -> (HTTP status, parsed JSON body or raw text)
Transport = Callable[[str, dict, float], tuple[int, Any]]


class OpenAlgoError(Exception):
    """``kind``: auth | connection | bad_request | rate_limited | server | no_data | error."""

    def __init__(self, message: str, kind: str = "error", status: int | None = None):
        super().__init__(message)
        self.kind = kind
        self.status = status


def validate_host(host: str) -> str:
    """Normalised OpenAlgo base URL (scheme + host[:port][/path]); raises ValueError."""
    host = (host or "").strip().rstrip("/")
    u = urlparse(host)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError("OpenAlgo host must look like http://127.0.0.1:5000")
    if u.username or u.password:
        raise ValueError("put the API key in the API key field, not in the host URL")
    if u.query or u.fragment:
        raise ValueError("the OpenAlgo host URL must not contain a query or fragment")
    path = u.path.rstrip("/")
    if path.endswith("/api/v1"):
        path = path[: -len("/api/v1")]
    return f"{u.scheme}://{u.netloc}{path}"


def requests_transport() -> Transport:
    import requests

    session = requests.Session()
    lock = threading.Lock()

    def send(url: str, payload: dict, timeout: float) -> tuple[int, Any]:
        try:
            with lock:  # one pooled session; requests are sequential anyway
                resp = session.post(url, json=payload, headers={"Content-Type": "application/json", "Accept": "application/json"}, timeout=timeout)
        except requests.Timeout as exc:
            raise OpenAlgoError(f"OpenAlgo did not answer within {timeout:.0f} s", "connection") from exc
        except requests.ConnectionError as exc:
            raise OpenAlgoError("cannot reach OpenAlgo: is it running at this address?", "connection") from exc
        except requests.RequestException as exc:  # pragma: no cover - rare transport errors
            raise OpenAlgoError(f"HTTP error talking to OpenAlgo: {type(exc).__name__}", "connection") from exc
        try:
            body: Any = resp.json()
        except ValueError:
            body = resp.text[:500]
        return resp.status_code, body

    return send


def _message(body: Any) -> str:
    if isinstance(body, dict):
        for k in ("message", "error", "detail"):
            if body.get(k):
                return str(body[k])[:300]
        return str(body)[:300]
    return str(body or "").strip()[:300]


def _is_no_data(msg: str) -> bool:
    m = msg.lower()
    return "no data" in m or "no record" in m or "no candle" in m or "not available for the specified" in m


def _is_symbol_error(msg: str) -> bool:
    m = msg.lower()
    return "symbol" in m or "token" in m or "instrument" in m


class OpenAlgoClient:
    """Minimal, throttled OpenAlgo REST client."""

    def __init__(
        self,
        host: str,
        api_key: str,
        *,
        transport: Transport | None = None,
        timeout_s: float = 30.0,
        min_interval_s: float = 0.34,
        max_attempts: int = 3,
        backoff_base_s: float = 1.0,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.host = validate_host(host)
        self._api_key = api_key
        self.base_url = f"{self.host}/api/v1/"
        self._send = transport or requests_transport()
        self.timeout_s = timeout_s
        self.min_interval_s = max(0.0, min_interval_s)
        self.max_attempts = max(1, max_attempts)
        self.backoff_base_s = backoff_base_s
        self._sleep = sleep
        self._clock = clock
        self._last = -1e18
        self._lock = threading.Lock()
        self.requests = 0  # sent requests (progress / tests)

    def _throttle(self) -> None:
        wait = self._last + self.min_interval_s - self._clock()
        if wait > 0:
            self._sleep(wait)
        self._last = self._clock()

    def post(self, endpoint: str, payload: dict[str, Any] | None = None, *, timeout_s: float | None = None) -> Any:
        """``data`` of a successful answer; raises :class:`OpenAlgoError` otherwise."""
        body_in = {"apikey": self._api_key, **(payload or {})}
        last: OpenAlgoError | None = None
        with self._lock:
            for attempt in range(self.max_attempts):
                self._throttle()
                self.requests += 1
                try:
                    status, body = self._send(self.base_url + endpoint, body_in, timeout_s or self.timeout_s)
                except OpenAlgoError as exc:
                    last = exc
                else:
                    msg = _message(body)
                    if status == 200 and isinstance(body, dict) and body.get("status") == "success":
                        return body.get("data")
                    if status == 200:
                        if _is_no_data(msg):
                            raise OpenAlgoError(msg or "no data", "no_data", status)
                        raise OpenAlgoError(msg or "OpenAlgo answered without data", "error", status)
                    if status in (401, 403):
                        raise OpenAlgoError(
                            "OpenAlgo refused the API key, or the broker session is logged out (log in to your broker in OpenAlgo; broker logins expire daily)",
                            "auth",
                            status,
                        )
                    if status == 404:
                        raise OpenAlgoError(msg or "no data", "no_data", status)
                    if status == 400 or status == 422:
                        if _is_no_data(msg):
                            raise OpenAlgoError(msg, "no_data", status)
                        raise OpenAlgoError(msg or f"HTTP {status}", "bad_request", status)
                    kind = "rate_limited" if status == 429 else "server"
                    last = OpenAlgoError(f"HTTP {status}: {msg}" if msg else f"HTTP {status}", kind, status)
                if attempt + 1 < self.max_attempts:
                    self._sleep(self.backoff_base_s * (2**attempt))
        assert last is not None
        raise last

    def ping(self, timeout_s: float | None = None) -> dict[str, Any]:
        data = self.post("ping", timeout_s=timeout_s)
        return data if isinstance(data, dict) else {"message": str(data)}

    def intervals(self) -> dict[str, list[str]]:
        data = self.post("intervals")
        if not isinstance(data, dict):
            return {}
        return {str(k): [str(x) for x in (v or [])] for k, v in data.items() if isinstance(v, list)}

    def history(self, symbol: str, exchange: str, interval: str, start: date, end: date, source: str = "api") -> list[dict[str, Any]]:
        try:
            data = self.post(
                "history",
                {"symbol": symbol, "exchange": exchange, "interval": interval, "start_date": start.isoformat(), "end_date": end.isoformat(), "source": source},
            )
        except OpenAlgoError as exc:
            if exc.kind == "no_data":
                return []
            raise
        if isinstance(data, dict):  # some servers wrap the rows ({"candles": [...]})
            data = data.get("candles") or data.get("data") or []
        return list(data or [])


def frame_from_rows(rows: list[dict[str, Any]], daily: bool) -> pd.DataFrame:
    """OpenAlgo history rows -> canonical OHLCV frame (IST bar start, adj_close missing)."""
    cols = OHLCV_COLUMNS + [ADJ_CLOSE]
    if not rows:
        return pd.DataFrame({c: pd.Series(dtype="float64") for c in cols}, index=pd.DatetimeIndex([], tz=IST, name="ts"))
    raw = pd.DataFrame(rows)
    raw.columns = [str(c).strip().lower() for c in raw.columns]
    tcol = next((c for c in ("timestamp", "time", "date", "datetime") if c in raw.columns), None)
    if tcol is None or any(c not in raw.columns for c in ("open", "high", "low", "close")):
        raise OpenAlgoError("OpenAlgo history rows have no timestamp / OHLC columns", "error")
    ts = raw[tcol]
    num = pd.to_numeric(ts, errors="coerce")
    if num.notna().all():
        unit = "ms" if float(num.abs().max()) > 1e11 else "s"
        idx = pd.DatetimeIndex(pd.to_datetime(num, unit=unit, utc=True)).tz_convert(IST)
    else:
        parsed = pd.DatetimeIndex(pd.to_datetime(ts, errors="coerce"))
        idx = parsed.tz_localize(IST) if parsed.tz is None else parsed.tz_convert(IST)
    if daily:
        idx = idx.normalize() + _SESSION_START
    frame = pd.DataFrame(
        {c: pd.to_numeric(raw[c], errors="coerce").to_numpy(dtype=float) if c in raw.columns else np.full(len(raw), np.nan) for c in OHLCV_COLUMNS},
        index=idx,
    )
    frame[ADJ_CLOSE] = np.nan  # brokers serve no dividend-adjusted close; never guessed
    frame = frame.astype("float64")
    frame = frame[frame.index.notna()]
    frame = frame.dropna(subset=["open", "high", "low", "close"], how="all")
    frame.index = pd.DatetimeIndex(frame.index).rename("ts")
    frame = frame[~frame.index.duplicated(keep="last")].sort_index()
    return frame


def resample_weekly(daily: pd.DataFrame) -> pd.DataFrame:
    """Daily candles -> weekly candles labelled Monday 09:15 IST (the canonical weekly bar start)."""
    cols = OHLCV_COLUMNS + [ADJ_CLOSE]
    if daily.empty:
        return daily[[c for c in cols if c in daily.columns]].copy()
    idx = pd.DatetimeIndex(daily.index).tz_convert(IST)
    days = idx.normalize()
    monday = days - pd.to_timedelta(days.day_of_week, unit="D")
    key = pd.DatetimeIndex(monday + _SESSION_START, name="ts")
    g = daily.groupby(key, sort=True)
    out = pd.DataFrame(
        {
            "open": g["open"].first(),
            "high": g["high"].max(),
            "low": g["low"].min(),
            "close": g["close"].last(),
            "volume": g["volume"].sum(min_count=1),
            ADJ_CLOSE: g[ADJ_CLOSE].last() if ADJ_CLOSE in daily.columns else np.nan,
        }
    ).astype("float64")
    out.index = pd.DatetimeIndex(out.index).tz_convert(IST).rename("ts")
    return out


@dataclass
class _Walk:
    requests: int = 0
    halvings: int = 0


class OpenAlgoProvider(MarketDataProvider):
    name = "openalgo"
    price_basis = PRICE_BASIS_BROKER
    cache_namespace = "ohlcv_openalgo"
    _PERIODS = {"1h": ["2y"], "1d": ["max"], "1wk": ["max"]}
    MIN_CHUNK_DAYS = 20

    def __init__(
        self,
        client: OpenAlgoClient,
        *,
        exchange: str = "NSE",
        source: str = "api",
        chunk_days: dict[str, int] | None = None,
        empty_stop: int = 2,
        earliest: date = NSE_START,
        daily_cache: Callable[[str], pd.DataFrame | None] | None = None,
        today: Callable[[], date] | None = None,
    ):
        self.client = client
        self.exchange = exchange
        self.source = source if source in ("api", "db") else "api"
        # ASSUMPTION: request sizes most brokers accept (Kite / Angel: 2000 days of
        # daily candles, 400 days of hourly). A refused size is halved automatically.
        self.chunk_days = {"D": 2000, "1h": 365, **(chunk_days or {})}
        self.empty_stop = max(1, empty_stop)
        self.earliest = earliest
        self.daily_cache = daily_cache
        self._today = today or (lambda: now_ist().date())
        self.broker: str | None = None

    def default_periods(self, interval: str) -> list[str]:
        return list(self._PERIODS[interval])

    def splits(self, symbol: str) -> dict[date, float] | None:
        return None  # OpenAlgo has no corporate-action endpoint

    # ------------------------------------------------------------ fetch
    def fetch(self, symbols, interval, *, period=None, start=None) -> FetchResult:
        if interval not in self._PERIODS:
            raise ValueError(f"unsupported interval {interval!r}")
        if start is None and period is None:
            period = self._PERIODS[interval][0]
        result = FetchResult(period_used=period if start is None else f"start={start}")
        todo = list(dict.fromkeys(symbols))
        for n, sym in enumerate(todo):
            try:
                frame = self._fetch_one(sym, interval, period, start)
            except OpenAlgoError as exc:
                if exc.kind in ("auth", "connection"):
                    # every further request fails the same way: stop the batch now
                    for rest in todo[n:]:
                        result.errors[rest] = f"OpenAlgo: {exc}"
                    result.notes.append(f"OpenAlgo {exc.kind} error; {len(todo) - n} symbols not attempted")
                    break
                result.errors[sym] = f"OpenAlgo: {exc}"
                continue
            except Exception as exc:  # malformed payload etc.: one symbol only
                log.warning("OpenAlgo %s %s failed: %s", sym, interval, exc)
                result.errors[sym] = f"OpenAlgo: {type(exc).__name__}: {exc}"
                continue
            if frame.empty:
                result.errors[sym] = "OpenAlgo returned no candles (symbol unknown to the broker, or no history)"
            else:
                result.data[sym] = frame
        return result

    def _fetch_one(self, sym: str, interval: str, period: str | None, start: date | None) -> pd.DataFrame:
        today = self._today()
        if interval == "1wk":
            return resample_weekly(self._weekly_daily(sym, start, today))
        oa = _OA_INTERVAL[interval]
        if start is not None:
            stop = start
        elif period == "max":
            stop = self.earliest
        else:
            stop = today - timedelta(days=_period_days(period or "2y"))
        return self._walk_back(sym, oa, stop, today)

    def _weekly_daily(self, sym: str, start: date | None, today: date) -> pd.DataFrame:
        if start is not None:
            begin = start - timedelta(days=start.weekday())  # whole weeks only
            return self._walk_back(sym, "D", begin, today)
        cached = self.daily_cache(sym) if self.daily_cache else None
        if cached is not None and len(cached) >= 5:
            last = pd.Timestamp(cached.index[-1]).tz_convert(IST).date()
            tail = self._walk_back(sym, "D", last - timedelta(days=10), today)
            if tail.empty:
                return cached
            merged = pd.concat([cached[cached.index < tail.index.min()], tail])
            return merged[~merged.index.duplicated(keep="last")].sort_index()
        return self._walk_back(sym, "D", self.earliest, today)

    def _walk_back(self, sym: str, oa_interval: str, stop: date, today: date) -> pd.DataFrame:
        daily = oa_interval == "D"
        end = today
        frames: list[pd.DataFrame] = []
        oldest: pd.Timestamp | None = None
        empty = 0
        for _ in range(400):  # hard bound; 2000-day chunks reach 1994 in < 10 steps
            if end < stop:
                break
            chunk = self.chunk_days[oa_interval]
            begin = max(stop, end - timedelta(days=chunk - 1))
            try:
                rows = self.client.history(sym, self.exchange, oa_interval, begin, end, self.source)
            except OpenAlgoError as exc:
                if exc.kind == "bad_request" and not _is_symbol_error(str(exc)) and chunk > self.MIN_CHUNK_DAYS and (end - begin).days >= self.MIN_CHUNK_DAYS:
                    self.chunk_days[oa_interval] = max(self.MIN_CHUNK_DAYS, chunk // 2)
                    log.info("OpenAlgo refused a %s-day %s request; trying %s days", chunk, oa_interval, self.chunk_days[oa_interval])
                    continue
                if frames and exc.kind in ("bad_request", "error"):
                    # older history the broker cannot serve: keep what was received
                    log.info("OpenAlgo %s %s: older history unavailable before %s (%s)", sym, oa_interval, end, exc)
                    break
                raise
            frame = frame_from_rows(rows, daily)
            if oldest is not None:
                frame = frame[frame.index < oldest]
            if frame.empty:
                empty += 1
                if empty >= self.empty_stop:
                    break
                end = begin - timedelta(days=1)
                continue
            empty = 0
            frames.append(frame)
            oldest = frame.index.min()
            # Continue just before the oldest candle received: a broker that returned
            # only the newer part of the range leaves no gap.
            end = oldest.tz_convert(IST).date() - timedelta(days=1)
        if not frames:
            return frame_from_rows([], daily)
        out = pd.concat(frames[::-1])
        out = out[~out.index.duplicated(keep="last")].sort_index()
        return out


def _period_days(period: str) -> int:
    p = period.strip().lower()
    if p.endswith("y"):
        return int(float(p[:-1]) * 365.25)
    if p.endswith("mo"):
        return int(float(p[:-2]) * 30.5)
    if p.endswith("d"):
        return int(p[:-1])
    return 730


def mask_key(key: str | None) -> str | None:
    if not key:
        return None
    return ("*" * 8) + key[-4:] if len(key) > 8 else "*" * len(key)
