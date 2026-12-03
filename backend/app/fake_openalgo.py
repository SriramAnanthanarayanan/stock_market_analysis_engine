"""SYNTHETIC fake OpenAlgo server for offline tests and the offline demo.

Implements the three endpoints the app uses (``ping``, ``intervals``, ``history``)
with the documented request / response shapes and error codes, on synthetic
candles. Never market data. Two ways to use it:

* in-process: ``FakeOpenAlgo(...).transport`` is an ``OpenAlgoClient`` transport;
* over HTTP: ``serve(fake, port)`` runs it on 127.0.0.1 (``scripts/synthetic_demo.py
  --fake-openalgo-port 5000``) so the real HTTP code path is exercised.
"""

from __future__ import annotations

import json
import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pandas as pd

from .timeutil import IST


class FakeOpenAlgo:
    def __init__(
        self,
        daily: dict[str, pd.DataFrame],
        hourly: dict[str, pd.DataFrame] | None = None,
        *,
        api_key: str = "test-openalgo-key-0001",
        broker: str = "fakebroker",
        max_days: dict[str, int] | None = None,
        last_n: int | None = None,
        daily_stamp: str = "ist_midnight",
        hourly_supported: bool = True,
    ):
        self.daily = daily
        self.hourly = hourly or {}
        self.api_key = api_key
        self.broker = broker
        self.max_days = {"D": 2000, "1h": 365, **(max_days or {})}
        self.last_n = last_n  # silently return only the newest N candles of a range
        self.daily_stamp = daily_stamp  # ist_midnight | utc_midnight | open
        self.hourly_supported = hourly_supported
        self.logged_in = True
        self.rate_limit_next = 0  # answer HTTP 429 this many times first
        self.requests: list[tuple[str, dict]] = []
        self._lock = threading.Lock()

    # ------------------------------------------------------------ transport
    def transport(self, url: str, payload: dict, timeout: float) -> tuple[int, Any]:
        endpoint = url.rstrip("/").rsplit("/", 1)[-1]
        with self._lock:
            self.requests.append((endpoint, {k: v for k, v in payload.items() if k != "apikey"}))
            if self.rate_limit_next > 0:
                self.rate_limit_next -= 1
                return 429, {"status": "error", "message": "Rate limit exceeded"}
        if payload.get("apikey") != self.api_key or not self.logged_in:
            return 403, {"status": "error", "message": "Invalid openalgo apikey"}
        if endpoint == "ping":
            return 200, {"status": "success", "data": {"broker": self.broker, "message": "pong"}}
        if endpoint == "intervals":
            hours = ["1h"] if self.hourly_supported else []
            return 200, {"status": "success", "data": {"seconds": [], "minutes": ["1m", "5m", "15m"], "hours": hours, "days": ["D"], "weeks": [], "months": []}}
        if endpoint == "history":
            return self._history(payload)
        return 404, {"status": "error", "message": f"unknown endpoint {endpoint}"}

    def _history(self, p: dict) -> tuple[int, Any]:
        interval = p.get("interval")
        if interval not in ("D", "1h") or (interval == "1h" and not self.hourly_supported):
            return 400, {"status": "error", "message": f"Interval {interval} is not supported by the broker"}
        try:
            start = date.fromisoformat(p["start_date"])
            end = date.fromisoformat(p["end_date"])
        except (KeyError, ValueError):
            return 400, {"status": "error", "message": "start_date / end_date must be YYYY-MM-DD"}
        if (end - start).days + 1 > self.max_days[interval]:
            return 400, {"status": "error", "message": f"Date range exceeds the maximum of {self.max_days[interval]} days for interval {interval}"}
        sym = p.get("symbol")
        frames = self.daily if interval == "D" else self.hourly
        if sym not in frames:
            return 400, {"status": "error", "message": f"Symbol {sym} not found for exchange {p.get('exchange')}"}
        df = frames[sym]
        days = pd.DatetimeIndex(df.index).tz_convert(IST).date
        sel = df[(days >= start) & (days <= end)]
        if self.last_n is not None:
            sel = sel.iloc[-self.last_n :]
        rows = []
        for ts, r in sel.iterrows():
            t = pd.Timestamp(ts).tz_convert(IST)
            if interval == "D":
                if self.daily_stamp == "utc_midnight":
                    stamp = int(pd.Timestamp(t.date(), tz="UTC").timestamp())
                elif self.daily_stamp == "open":
                    stamp = int(t.timestamp())
                else:
                    stamp = int(pd.Timestamp(t.date(), tz=IST).timestamp())
            else:
                stamp = int(t.timestamp())
            vol = r.get("volume")
            rows.append(
                {
                    "timestamp": stamp,
                    "open": float(r["open"]),
                    "high": float(r["high"]),
                    "low": float(r["low"]),
                    "close": float(r["close"]),
                    "volume": 0 if vol != vol else int(vol),
                    "oi": 0,
                }
            )
        return 200, {"status": "success", "data": rows}


def serve(fake: FakeOpenAlgo, port: int, host: str = "127.0.0.1") -> ThreadingHTTPServer:
    """Serve ``fake`` over HTTP in a daemon thread (offline demo)."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 - http.server API
            n = int(self.headers.get("Content-Length") or 0)
            try:
                payload = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                payload = {}
            status, body = fake.transport(self.path, payload, 30.0)
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, fmt: str, *args: Any) -> None:  # quiet
            return

    srv = ThreadingHTTPServer((host, port), Handler)
    threading.Thread(target=srv.serve_forever, name="fake-openalgo", daemon=True).start()
    return srv
