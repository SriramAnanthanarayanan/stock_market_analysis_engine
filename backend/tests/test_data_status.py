"""Data status (download coverage), data health checks and the debug-log export."""

from __future__ import annotations

import io
import json
import time
import zipfile
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from app import datastatus as ds
from app.synthetic import random_walk
from app.timeutil import IST
from tests.test_api import refresh, wait_scan


def _scan(client, tf="1d"):
    st = wait_scan(client, refresh(client, timeframe=tf)["scan_id"])
    assert st["state"] == "completed"
    return st


def test_coverage_counts_states_per_interval(client_env):
    client, s, provider, settings = client_env
    _scan(client)
    st = client.get("/api/data/status").json()
    d = {x["interval"]: x for x in st["intervals"]}
    assert d["1d"]["universe"] == 5
    c = d["1d"]["counts"]
    assert c["ok"] + c["stale"] == 4 and c["error"] == 1 and c["missing"] == 0  # FAIL1 has no data
    assert d["1d"]["median_years"] is not None and sum(b["count"] for b in d["1d"]["buckets"]) == 4
    assert d["1wk"]["counts"]["missing"] == 5 and d["1wk"]["status"] == "incomplete"
    assert st["source"]["active"] == "yahoo" and any(x["key"] == "indices" for x in st["datasets"])
    # on 2026-10-31 the fixture candles (last 2026-10-30) hold the latest completed daily bar
    rows = ds.symbol_rows(s, "1d", now=datetime(2026, 10, 31, 10, 0, tzinfo=IST))
    states = {r["symbol"]: r["state"] for r in rows}
    assert states == {"FCHAN": "ok", "ATRI": "ok", "RECT": "ok", "RWALK": "ok", "FAIL1": "error"}
    summ = ds.interval_summary(s, "1d", now=datetime(2026, 10, 31, 10, 0, tzinfo=IST), rows=rows)
    assert summ["status"] == "complete_with_errors" and summ["up_to_date_pct"] == 80.0


def test_symbols_endpoint_filters(client_env):
    client, s, provider, settings = client_env
    _scan(client)
    r = client.get("/api/data/symbols", params={"interval": "1d", "state": "error"}).json()
    assert [x["symbol"] for x in r["items"]] == ["FAIL1"] and "fixture" in (r["items"][0]["error"] or "")
    r = client.get("/api/data/symbols", params={"interval": "1d", "q": "walk"}).json()
    assert [x["symbol"] for x in r["items"]] == ["RWALK"] and r["items"][0]["years"] > 1
    e = client.get("/api/data/errors").json()
    assert e["total"] >= 1 and e["groups"][0]["count"] >= 1


def test_health_checks_flag_problems_without_changing_data(calendar):
    df = random_walk(400, calendar, seed=9)
    thr = pd.Timestamp(df.index[-1])
    assert ds.check_frame(df, "1d", calendar, thr) == []  # clean synthetic series
    bad = df.copy()
    bad.iloc[10, bad.columns.get_loc("high")] = bad.iloc[10]["low"] - 1  # impossible candle
    bad = pd.concat([bad, bad.iloc[[20]]])  # duplicate + out of order
    found = {f["check"] for f in ds.check_frame(bad, "1d", calendar, thr)}
    assert {"bad_ohlc", "duplicates", "unsorted"} <= found
    # an unadjusted 1:2 split: prices halve overnight on the ex-date
    split = df.copy()
    k = 300
    split.iloc[k:, [split.columns.get_loc(c) for c in ("open", "high", "low", "close")]] /= 2.0
    ex = split.index[k].date().isoformat()
    f = {x["check"]: x for x in ds.check_frame(split, "1d", calendar, thr, [{"ex_date": ex, "factor": 2.0, "label": "Split 1:2"}])}
    assert "big_gap" in f and "unadjusted_split" in f and f["unadjusted_split"]["dates"] == [ex]
    assert "unadjusted_split" not in {x["check"] for x in ds.check_frame(df, "1d", calendar, thr, [{"ex_date": ex, "factor": 2.0}])}
    # missing sessions (holiday-calendar years only), zero volume, flat prints, stale, short history
    gap = df.drop(df.index[[-30, -31]])
    gap.iloc[-60:, gap.columns.get_loc("volume")] = np.nan
    flat_i = gap.index[-5]
    gap.loc[flat_i, ["open", "high", "low", "close"]] = gap.loc[flat_i, "close"]
    f = {x["check"]: x for x in ds.check_frame(gap, "1d", calendar, thr + pd.Timedelta(days=7))}
    assert f["missing_sessions"]["count"] == 2 and "zero_volume" in f and "flat_prints" in f and "stale" in f
    assert "short_history" in {x["check"] for x in ds.check_frame(df.iloc[-30:], "1d", calendar, thr)}
    assert df.equals(random_walk(400, calendar, seed=9))  # input never modified


def test_health_job_runs_in_background_and_persists(client_env):
    client, s, provider, settings = client_env
    _scan(client)
    job = client.post("/api/data/health/run", params={"interval": "1d"}).json()
    assert job["state"] in ("running", "done")
    for _ in range(200):
        st = client.get("/api/data/health", params={"interval": "1d"}).json()
        if st["job"]["state"] != "running":
            break
        time.sleep(0.05)
    assert st["job"]["state"] == "done", st
    res = st["result"]
    assert res["symbols_checked"] == 4 and {c["check"] for c in res["checks"]} == set(ds.CHECKS)
    assert (settings.data_dir / "data_health_1d.json").exists()


def test_log_export_has_no_secrets_and_short_paths(client_env):
    client, s, provider, settings = client_env
    _scan(client)
    key = "super-secret-openalgo-key-9876"
    client.put("/api/data-source/openalgo", json={"api_key": key})
    import logging

    logging.getLogger("app.test").warning("a log line mentioning %s by accident", key)
    r = client.get("/api/data/logs/export")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert "attachment" in r.headers["content-disposition"]
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    names = set(zf.namelist())
    assert {"README.txt", "health.json", "data_status.json", "download_errors.csv", "market_data.csv", "scans.csv", "recent-log.txt"} <= names
    blob = "".join(zf.read(n).decode("utf-8", errors="replace") for n in names)
    assert key not in blob and "<redacted>" in blob
    assert str(settings.cache_dir) not in blob and "<cache>" in zf.read("market_data.csv").decode()
    assert "FAIL1" in zf.read("download_errors.csv").decode()


def test_redaction_covers_windows_json_and_nested_folders():
    app = r"D:\Learning Material\pas"
    roots = ds._path_roots([(Path(app + r"\backend\cache"), "<cache>"), (Path(app), "<app>"), (Path("."), "<cwd>")])
    text = json.dumps({"bundle": app + r"\backend\.cache\ca.pem", "csv": app + r"\backend\cache\ohlcv\1d\SBIN.csv"}) + "\n" + app + r"\logs\backend.log"
    out = ds._redact(text, ["k-123"], roots)
    assert "Learning Material" not in out
    assert "<cache>" in out and "<app>" in out and "<cwd>" not in out  # nested folder keeps its own label; "." ignored
