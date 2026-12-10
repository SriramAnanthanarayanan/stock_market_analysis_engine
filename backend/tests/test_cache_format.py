"""Candle cache file format: Parquet (default) and CSV, the background conversion
and the storage summary. Offline; fixture data only."""

from __future__ import annotations

import os
import time

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import select

from app import database as db
from app.data import cachefile
from app.data.store import OhlcvStore
from app.scanner import ScanRequest
from app.timeutil import IST
from tests.conftest import FNO_CSV, NIFTY_CSV, FixtureProvider, fixture_frames, make_settings

pytestmark = pytest.mark.skipif(not cachefile.parquet_available(), reason="pyarrow is not installed")


def candles(n: int = 300, *, adj: bool = True, hourly: bool = False, seed: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    if hourly:
        idx = pd.date_range("2024-01-01 09:15", periods=n, freq="h", tz=IST)
    else:
        idx = pd.bdate_range("2019-01-01", periods=n, tz=IST)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.02, n)))
    df = pd.DataFrame(
        {
            "open": close * (1 + rng.normal(0, 0.003, n)),
            "high": close * (1 + np.abs(rng.normal(0, 0.01, n))),
            "low": close * (1 - np.abs(rng.normal(0, 0.01, n))),
            "close": close,
            "volume": rng.integers(1_000, 5_000_000, n).astype("float64"),
        },
        index=pd.DatetimeIndex(idx, name="ts"),
    )
    df.loc[df.index[::17], "volume"] = np.nan  # missing volume stays missing (09:15 hourly bars)
    df.loc[df.index[5], "high"] = 1234.5678901234567  # full float64 precision
    df.loc[df.index[6], "low"] = 1e-9
    if adj:
        df["adj_close"] = close * 0.97
    return df


@pytest.fixture
def engine(tmp_path):
    e = db.make_engine(tmp_path / "t.db")
    db.migrate(e)
    yield e
    e.dispose()


def test_parquet_and_csv_load_identical_frames(tmp_path, engine):
    for adj in (True, False):  # broker caches have no adj_close column
        for hourly in (False, True):
            df = candles(adj=adj, hourly=hourly)
            pq_store = OhlcvStore(tmp_path / f"p{adj}{hourly}", engine, "fixture", file_format="parquet")
            csv_store = OhlcvStore(tmp_path / f"c{adj}{hourly}", engine, "fixture", file_format="csv")
            assert pq_store.save("ABC", "1d", df).suffix == ".parquet"
            assert csv_store.save("ABC", "1d", df).suffix == ".csv"
            a, b = pq_store.load("ABC", "1d"), csv_store.load("ABC", "1d")
            pd.testing.assert_frame_equal(a, b, check_exact=True)
            assert list(a.columns) == ["open", "high", "low", "close", "volume", "adj_close"]
            assert str(a.index.tz) == "Asia/Kolkata" and a.index.name == "ts"
            assert a["volume"].isna().sum() == df["volume"].isna().sum()
            assert a["adj_close"].isna().all() == (not adj)
            assert np.array_equal(a.index.asi8 // 1000 if a.index.unit == "ns" else a.index.asi8, df.index.as_unit("us").asi8)
            assert (a["high"].to_numpy() == df["high"].to_numpy()).all()


def test_parquet_is_much_smaller_than_csv(tmp_path, engine):
    df = candles(2000)
    p = OhlcvStore(tmp_path / "p", engine, "fixture", file_format="parquet").save("ABC", "1d", df)
    c = OhlcvStore(tmp_path / "c", engine, "fixture", file_format="csv").save("ABC", "1d", df)
    assert p.stat().st_size * 3 < c.stat().st_size


def test_parquet_store_reads_old_csv_and_save_replaces_it(tmp_path, engine):
    df = candles()
    OhlcvStore(tmp_path, engine, "fixture", file_format="csv").save("M&M", "1d", df)
    store = OhlcvStore(tmp_path, engine, "fixture", file_format="parquet")
    assert store.path("M&M", "1d").name == "M&M.csv"
    before = store.load("M&M", "1d")
    assert before is not None and len(before) == len(df)
    store.save("M&M", "1d", before)
    assert store.path("M&M", "1d").name == "M&M.parquet"
    assert not (tmp_path / "ohlcv" / "1d" / "M&M.csv").exists()
    pd.testing.assert_frame_equal(store.load("M&M", "1d"), before, check_exact=True)
    assert store.path("NOPE", "1d").name == "NOPE.parquet" and store.load("NOPE", "1d") is None


def test_newest_file_wins_when_both_formats_exist(tmp_path, engine):
    store = OhlcvStore(tmp_path, engine, "fixture", file_format="parquet")
    old, new = candles(50, seed=1), candles(60, seed=2)
    pq_path = OhlcvStore(tmp_path, engine, "fixture", file_format="parquet").save("X", "1d", old)
    csv_path = tmp_path / "ohlcv" / "1d" / "X.csv"
    cachefile.write_candles(csv_path, new)  # e.g. a delete that failed on Windows
    t = time.time()
    os.utime(pq_path, (t - 100, t - 100))
    os.utime(csv_path, (t, t))
    assert store.path("X", "1d") == csv_path and len(store.load("X", "1d")) == 60
    os.utime(csv_path, (t - 100, t - 100))  # tie -> the configured format
    assert store.path("X", "1d") == pq_path and len(store.load("X", "1d")) == 50


def test_without_pyarrow_the_cache_stays_csv(tmp_path, engine, monkeypatch):
    monkeypatch.setattr(cachefile, "parquet_available", lambda: False)
    assert cachefile.effective_format("parquet") == "csv"
    store = OhlcvStore(tmp_path, engine, "fixture", file_format="parquet")
    assert store.file_format == "csv"
    assert store.save("ABC", "1d", candles()).suffix == ".csv"
    res = cachefile.convert_cache(tmp_path, "parquet")
    assert res["skipped"] and (tmp_path / "ohlcv" / "1d" / "ABC.csv").exists()


def test_unknown_format_falls_back_to_parquet():
    assert cachefile.normalise_format(" CSV ") == "csv"
    assert cachefile.normalise_format("feather") == "parquet"
    assert cachefile.normalise_format(None) == "parquet"


def _write_csv_cache(root, engine):
    """A CSV cache like the one of an older version: stocks, broker and hourly files."""
    frames = {}
    for ns, provider in (("ohlcv", "yahoo"), ("ohlcv_openalgo", "openalgo")):
        store = OhlcvStore(root, engine, provider, namespace=ns, file_format="csv")
        for i, (sym, iv) in enumerate((("SBIN", "1d"), ("SBIN", "1wk"), ("M&M", "1d"), ("NIFTY_50", "1d"), ("RELIANCE", "1h"))):
            df = candles(400 + i, adj=ns == "ohlcv", hourly=iv == "1h", seed=i)
            p = store.save(sym, iv, df)
            store.upsert_meta(sym, iv, file_path=str(p), rows=len(df), status="ok")
            frames[(ns, sym, iv)] = store.load(sym, iv)
    return frames


def test_conversion_to_parquet_and_back_is_exact(tmp_path, engine):
    frames = _write_csv_cache(tmp_path, engine)
    stray = tmp_path / "ohlcv" / "1d" / "SBIN.csv.tmp"
    stray.write_text("half-written")
    os.utime(stray, (time.time() - 2 * cachefile.STALE_TMP_S,) * 2)
    res = cachefile.convert_cache(tmp_path, "parquet")
    assert res["total"] == len(frames) and res["converted"] == len(frames) and res["failed"] == 0
    assert res["tmp_removed"] == 1 and not stray.exists()
    assert res["bytes_after"] * 3 < res["bytes_before"]
    assert not list(tmp_path.glob("ohlcv*/*/*.csv"))
    for (ns, sym, iv), before in frames.items():
        store = OhlcvStore(tmp_path, engine, "x", namespace=ns, file_format="parquet")
        assert store.path(sym, iv).suffix == ".parquet"
        pd.testing.assert_frame_equal(store.load(sym, iv), before, check_exact=True)
    again = cachefile.convert_cache(tmp_path, "parquet")  # idempotent
    assert again["total"] == 0 and again["already"] == len(frames) and again["converted"] == 0
    back = cachefile.convert_cache(tmp_path, "csv")  # rollback for older app versions
    assert back["converted"] == len(frames) and not list(tmp_path.glob("ohlcv*/*/*.parquet"))
    for (ns, sym, iv), before in frames.items():
        store = OhlcvStore(tmp_path, engine, "x", namespace=ns, file_format="csv")
        pd.testing.assert_frame_equal(store.load(sym, iv), before, check_exact=True)


def test_conversion_keeps_the_original_when_the_check_fails(tmp_path, engine, monkeypatch):
    frames = _write_csv_cache(tmp_path, engine)
    monkeypatch.setattr(cachefile, "frames_identical", lambda a, b: False)
    res = cachefile.convert_cache(tmp_path, "parquet")
    assert res["converted"] == 0 and res["failed"] == len(frames) and res["errors"]
    assert len(list(tmp_path.glob("ohlcv*/*/*.csv"))) == len(frames)
    assert not list(tmp_path.glob("ohlcv*/*/*.parquet"))


def test_conversion_drops_a_stale_copy_older_than_the_target(tmp_path, engine):
    store = OhlcvStore(tmp_path, engine, "fixture", file_format="parquet")
    p = store.save("X", "1d", candles())
    stale = tmp_path / "ohlcv" / "1d" / "X.csv"
    cachefile.write_candles(stale, candles(10))
    t = time.time()
    os.utime(stale, (t - 100, t - 100))
    os.utime(p, (t, t))
    res = cachefile.convert_cache(tmp_path, "parquet")
    assert res["stale_removed"] == 1 and res["already"] == 1 and not stale.exists() and p.exists()


def _detections(s, scan_id):
    t, e = db.detections, db.signal_evidence
    with s.engine.connect() as conn:
        dets = sorted(
            tuple(r)
            for r in conn.execute(
                select(t.c.symbol, t.c.pattern, t.c.status, t.c.quality, t.c.formation_start, t.c.formation_end, t.c.metrics_json).where(t.c.scan_id == scan_id)
            )
        )
        ev = sorted(
            tuple(r)
            for r in conn.execute(
                select(e.c.symbol, e.c.source, e.c.signal_type, e.c.direction, e.c.signal_time, e.c.status, e.c.quality, e.c.strength, e.c.metrics_json).where(e.c.scan_id == scan_id)
            )
        )
    return dets, ev


def test_scan_results_identical_after_converting_the_cache(tmp_path, calendar):
    """Hard rule 9 for the format change: a CSV cache converted to Parquet gives the same scan."""
    from app.services import Services

    provider = FixtureProvider(fixture_frames(calendar), fail={"FAIL1"})
    s1 = Services(make_settings(tmp_path, cache_format="csv"), provider=provider)
    s1.startup(background=False)
    s1.universe.refresh_nifty500(text=NIFTY_CSV, source="fixture")
    s1.universe.refresh_fno(text=FNO_CSV, source="fixture")
    first = s1.scans.run_now(ScanRequest("all", "1d", trigger="manual"))
    dets1, ev1 = _detections(s1, first)
    s1.shutdown()
    assert dets1 and ev1
    assert list(tmp_path.glob("cache/ohlcv/1d/*.csv")) and not list(tmp_path.glob("cache/ohlcv/1d/*.parquet"))

    provider2 = FixtureProvider(fixture_frames(calendar), fail={"FAIL1"})
    s2 = Services(make_settings(tmp_path), provider=provider2)
    s2.startup(background=False)
    job = s2.storage.start_conversion(background=False)
    assert job["state"] == "done" and job["converted"] >= 4 and job["failed"] == 0
    assert not list(tmp_path.glob("cache/ohlcv/*/*.csv"))
    with s2.engine.connect() as conn:
        paths = [r[0] for r in conn.execute(select(db.market_data.c.file_path).where(db.market_data.c.status == "ok"))]
    assert paths and all(p.endswith(".parquet") for p in paths)
    second = s2.scans.run_now(ScanRequest("all", "1d", trigger="manual"))
    dets2, ev2 = _detections(s2, second)
    s2.shutdown()
    assert all(c[0] == ("FAIL1",) for c in provider2.calls)  # the scan read the converted cache
    assert dets2 == dets1
    assert ev2 == ev1


def test_storage_summary_lists_locations_and_formats(tmp_path, calendar):
    from app.datastatus import coverage
    from app.services import Services

    s = Services(make_settings(tmp_path, cache_format="csv"), provider=FixtureProvider(fixture_frames(calendar)))
    s.startup(background=False)
    s.store.save("ABC", "1d", candles())
    st = s.storage.summary(max_age_s=0)
    assert st["cache_format"] == "csv" and st["requested_format"] == "csv" and st["parquet_available"]
    keys = {x["key"] for x in st["locations"]}
    assert {"db", "cache/ohlcv", "data", "logs"} <= keys
    ohlcv = next(x for x in st["candles"] if x["namespace"] == "ohlcv")
    day = next(x for x in ohlcv["intervals"] if x["interval"] == "1d")
    assert day["csv"]["files"] == 1 and day["parquet"]["files"] == 0
    assert st["total_bytes"] >= sum(x["bytes"] for x in st["locations"] if x["key"] == "db") > 0
    assert "storage" in coverage(s) and coverage(s)["storage"]["conversion"]["state"] == "idle"
    s.shutdown()
