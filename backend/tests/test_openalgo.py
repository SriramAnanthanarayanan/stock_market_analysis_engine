"""OpenAlgo broker data provider + data-source switching (offline: in-process fake server)."""

from __future__ import annotations

import time
from datetime import date

import numpy as np
import pandas as pd
import pytest

from app.fake_openalgo import FakeOpenAlgo, serve
from app.providers.base import PRICE_BASIS_BROKER, PRICE_BASIS_RAW
from app.providers.openalgo import (
    OpenAlgoClient,
    OpenAlgoError,
    OpenAlgoProvider,
    frame_from_rows,
    mask_key,
    resample_weekly,
    validate_host,
)
from app.scanner import get_scan
from app.synthetic import random_walk
from app.timeutil import IST

KEY = "test-openalgo-key-0001"
TODAY = date(2026, 11, 2)


def _client(fake: FakeOpenAlgo, **kw) -> OpenAlgoClient:
    return OpenAlgoClient("http://127.0.0.1:5000", kw.pop("key", KEY), transport=fake.transport, min_interval_s=0, backoff_base_s=0, sleep=lambda s: None, **kw)


def _provider(fake: FakeOpenAlgo, **kw) -> OpenAlgoProvider:
    return OpenAlgoProvider(_client(fake), today=lambda: TODAY, **kw)


@pytest.fixture(scope="module")
def long_daily(calendar):
    return random_walk(3200, calendar, seed=21)  # ~12.5 years of weekday sessions


# ---------------------------------------------------------------- parsing
@pytest.mark.parametrize("stamp", ["ist_midnight", "utc_midnight", "open"])
def test_daily_timestamps_map_to_0915_ist_of_the_same_date(calendar, stamp):
    df = random_walk(30, calendar, seed=3)
    fake = FakeOpenAlgo({"ABC": df}, daily_stamp=stamp)
    rows = _client(fake).history("ABC", "NSE", "D", date(2026, 9, 1), date(2026, 10, 30))
    out = frame_from_rows(rows, daily=True)
    exp = df[df.index.date >= date(2026, 9, 1)]
    assert list(out.index) == list(exp.index)  # 09:15 IST of every session
    assert np.allclose(out["close"], exp["close"]) and out["adj_close"].isna().all()  # never guessed


def test_frame_from_rows_accepts_ms_epochs_and_iso_strings():
    ts = pd.Timestamp("2026-10-29 10:15", tz=IST)
    rows = [{"timestamp": int(ts.timestamp() * 1000), "open": 1, "high": 2, "low": 0.5, "close": 1.5, "volume": 10}]
    assert frame_from_rows(rows, daily=False).index[0] == ts
    rows = [{"timestamp": "2026-10-29 10:15:00", "open": 1, "high": 2, "low": 0.5, "close": 1.5, "volume": 10}]
    assert frame_from_rows(rows, daily=False).index[0] == ts  # naive strings are IST
    assert frame_from_rows([], daily=True).empty


def test_weekly_candles_aggregate_daily_on_monday_0915(calendar):
    df = random_walk(40, calendar, seed=4)
    df.iloc[3, df.columns.get_loc("volume")] = np.nan
    wk = resample_weekly(df)
    assert all(t.weekday() == 0 and (t.hour, t.minute) == (9, 15) for t in wk.index)
    first = df[(df.index >= wk.index[1]) & (df.index < wk.index[2])]
    row = wk.iloc[1]
    assert row["open"] == first["open"].iloc[0] and row["close"] == first["close"].iloc[-1]
    assert row["high"] == first["high"].max() and row["low"] == first["low"].min()
    assert row["volume"] == pytest.approx(first["volume"].sum())


def test_host_validation_and_key_mask():
    assert validate_host("http://127.0.0.1:5000/") == "http://127.0.0.1:5000"
    assert validate_host("https://algo.example.org/api/v1") == "https://algo.example.org"
    for bad in ("127.0.0.1:5000", "ftp://x", "http://user:pw@host:5000", "http://h:5000/?apikey=1"):
        with pytest.raises(ValueError):
            validate_host(bad)
    assert mask_key("abcdefghijkl") == "********ijkl" and mask_key(None) is None


# ---------------------------------------------------------------- client
def test_client_errors_never_contain_the_key(calendar):
    fake = FakeOpenAlgo({"ABC": random_walk(10, calendar)})
    with pytest.raises(OpenAlgoError) as e:
        _client(fake, key="wrong-key-123456").ping()
    assert e.value.kind == "auth" and "wrong-key" not in str(e.value) and "logged out" in str(e.value)
    fake.logged_in = False
    with pytest.raises(OpenAlgoError) as e:
        _client(fake).ping()
    assert e.value.kind == "auth"


def test_client_retries_rate_limits_and_reports_connection_errors(calendar):
    fake = FakeOpenAlgo({"ABC": random_walk(10, calendar)})
    fake.rate_limit_next = 2
    assert _client(fake, max_attempts=3).ping()["broker"] == "fakebroker"

    def down(url, payload, timeout):
        raise OpenAlgoError("cannot reach OpenAlgo: is it running at this address?", "connection")

    c = OpenAlgoClient("http://127.0.0.1:5999", KEY, transport=down, min_interval_s=0, backoff_base_s=0, sleep=lambda s: None)
    with pytest.raises(OpenAlgoError) as e:
        c.ping()
    assert e.value.kind == "connection" and c.requests == 3


def test_client_throttles_requests(calendar):
    fake = FakeOpenAlgo({"ABC": random_walk(10, calendar)})
    t = [0.0]
    slept: list[float] = []

    def sleep(s):
        slept.append(s)
        t[0] += s

    c = OpenAlgoClient("http://127.0.0.1:5000", KEY, transport=fake.transport, min_interval_s=0.5, sleep=sleep, clock=lambda: t[0])
    for _ in range(3):
        c.ping()
    assert slept == [0.5, 0.5]


# ---------------------------------------------------------------- provider
def test_full_daily_history_walks_back_without_gaps_or_duplicates(long_daily):
    fake = FakeOpenAlgo({"ABC": long_daily})
    prov = _provider(fake)
    res = prov.fetch(["ABC"], "1d", period="max")
    got = res.data["ABC"]
    assert list(got.index) == list(long_daily.index)
    assert np.allclose(got["close"], long_daily["close"])
    hist = [p for e, p in fake.requests if e == "history"]
    assert 3 <= len(hist) <= 6  # 2000-day chunks + 2 empty probes, not one request per year


def test_refused_range_is_halved_and_remembered(long_daily):
    fake = FakeOpenAlgo({"ABC": long_daily}, max_days={"D": 400})
    prov = _provider(fake)
    got = prov.fetch(["ABC"], "1d", period="max").data["ABC"]
    assert list(got.index) == list(long_daily.index)
    assert prov.chunk_days["D"] <= 400
    n = len(fake.requests)
    prov.fetch(["ABC"], "1d", period="max")
    refused = [p for e, p in fake.requests[n:] if e == "history" and (date.fromisoformat(p["end_date"]) - date.fromisoformat(p["start_date"])).days + 1 > 400]
    assert refused == []  # the learned size is reused


def test_broker_returning_only_the_newest_part_of_a_range_leaves_no_gap(long_daily):
    fake = FakeOpenAlgo({"ABC": long_daily}, last_n=250)
    got = _provider(fake).fetch(["ABC"], "1d", period="max").data["ABC"]
    assert list(got.index) == list(long_daily.index)


def test_unknown_symbol_is_not_retried_with_smaller_ranges(long_daily):
    fake = FakeOpenAlgo({"ABC": long_daily})
    res = _provider(fake).fetch(["NOPE", "ABC"], "1d", period="max")
    assert "NOPE" in res.errors and "not found" in res.errors["NOPE"]
    assert len([p for e, p in fake.requests if e == "history" and p["symbol"] == "NOPE"]) == 1
    assert "ABC" in res.data


def test_auth_failure_stops_the_batch(long_daily):
    fake = FakeOpenAlgo({"ABC": long_daily, "DEF": long_daily})
    fake.logged_in = False
    res = _provider(fake).fetch(["ABC", "DEF"], "1d", period="max")
    assert set(res.errors) == {"ABC", "DEF"} and len(fake.requests) == 1  # 403 is final: no retry, no further symbol


def test_incremental_and_hourly_requests(long_daily, calendar):
    from app.synthetic import intraday_index, with_index

    hourly = with_index(random_walk(7 * 300, calendar, seed=8), intraday_index(7 * 300, calendar))
    fake = FakeOpenAlgo({"ABC": long_daily}, {"ABC": hourly})
    prov = _provider(fake)
    inc = prov.fetch(["ABC"], "1d", start=date(2026, 10, 20)).data["ABC"]
    assert inc.index[0].date() >= date(2026, 10, 20) and inc.index[-1] == long_daily.index[-1]
    h = prov.fetch(["ABC"], "1h", period="2y").data["ABC"]
    assert h.index[-1] == hourly.index[-1] and h.index[0] >= pd.Timestamp("2024-11-01", tz=IST)
    assert {(t.hour, t.minute) for t in h.index} <= {(9, 15), (10, 15), (11, 15), (12, 15), (13, 15), (14, 15), (15, 15)}


def test_weekly_full_download_reuses_cached_daily_candles(long_daily):
    fake = FakeOpenAlgo({"ABC": long_daily})
    cached = long_daily[long_daily.index.date < date(2026, 10, 1)]
    prov = _provider(fake, daily_cache=lambda s: cached)
    wk = prov.fetch(["ABC"], "1wk", period="max").data["ABC"]
    exp = resample_weekly(long_daily)
    assert list(wk.index) == list(exp.index)
    assert np.allclose(wk[["open", "high", "low", "close"]], exp[["open", "high", "low", "close"]])
    assert np.allclose(wk["volume"], exp["volume"], rtol=1e-3)  # the broker reports whole shares
    hist = [p for e, p in fake.requests if e == "history"]
    assert len(hist) <= 3 and all(p["start_date"] >= "2026-09" for p in hist)  # only the tail


def test_real_http_transport_against_a_local_fake_server(long_daily):
    fake = FakeOpenAlgo({"ABC": long_daily})
    srv = serve(fake, 0)
    try:
        port = srv.server_address[1]
        c = OpenAlgoClient(f"http://127.0.0.1:{port}", KEY, min_interval_s=0)
        assert c.ping()["broker"] == "fakebroker"
        rows = c.history("ABC", "NSE", "D", date(2026, 10, 1), date(2026, 10, 30))
        assert len(frame_from_rows(rows, True)) > 15
        bad = OpenAlgoClient(f"http://127.0.0.1:{port}", "nope-nope-nope", min_interval_s=0)
        with pytest.raises(OpenAlgoError) as e:
            bad.ping()
        assert e.value.kind == "auth"
    finally:
        srv.shutdown()


# ---------------------------------------------------------------- API + switching
def _fake_for(provider) -> FakeOpenAlgo:
    daily = {sym: df for (sym, iv), df in provider.frames.items() if iv == "1d"}
    hourly = {sym: df for (sym, iv), df in provider.frames.items() if iv == "1h"}
    return FakeOpenAlgo(daily, hourly)


def _wait(client, scan_id, timeout=60):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = client.get(f"/api/scan/status/{scan_id}").json()
        if st["state"] not in ("queued", "running"):
            return st
        time.sleep(0.05)
    raise AssertionError("scan did not finish")


def test_data_source_defaults_to_yahoo_with_educational_disclaimer(client_env):
    client, s, provider, settings = client_env
    ds = client.get("/api/data-source").json()
    assert ds["active"] == "yahoo" and ds["educational_use"] is True
    assert "Educational use only" in ds["disclaimer"] and "OpenAlgo" in ds["disclaimer"]
    assert ds["openalgo"]["api_key_set"] is False and ds["openalgo"]["host"] == "http://127.0.0.1:5000"
    assert client.get("/api/health").json()["data_source"]["active"] == "yahoo"


def test_openalgo_settings_never_return_the_key(client_env):
    client, s, provider, settings = client_env
    r = client.put("/api/data-source/openalgo", json={"host": "http://127.0.0.1:5000/", "api_key": KEY})
    assert r.status_code == 200, r.text
    assert KEY not in r.text and r.json()["openalgo"]["api_key_masked"].endswith(KEY[-4:])
    assert KEY not in client.get("/api/data-source").text and KEY not in client.get("/api/health").text
    assert client.put("/api/data-source/openalgo", json={"host": "localhost:5000"}).status_code == 422
    assert client.put("/api/data-source/openalgo", json={"api_key": "has space"}).status_code == 422


def test_connection_test_reports_broker_and_sample(client_env):
    client, s, provider, settings = client_env
    fake = _fake_for(provider)
    s.datasource.transport_factory = lambda: fake.transport
    assert client.post("/api/data-source/openalgo/test", json={}).status_code == 422  # no key yet
    client.put("/api/data-source/openalgo", json={"api_key": KEY})
    t = client.post("/api/data-source/openalgo/test", json={"symbol": "RWALK"}).json()
    assert t["ok"] is False or t["sample"]  # RWALK ends 2026-10-30: may be older than 20 days
    t = client.post("/api/data-source/openalgo/test", json={"symbol": "RWALK", "api_key": "wrong-wrong-wrong"}).json()
    assert t["ok"] is False and t["error_kind"] == "auth" and "wrong-wrong" not in str(t)
    fake.logged_in = False
    t = client.post("/api/data-source/openalgo/test", json={"symbol": "RWALK"}).json()
    assert t["ok"] is False and t["error_kind"] == "auth"


def test_switch_to_broker_downloads_into_its_own_folder_and_back(client_env, monkeypatch):
    client, s, provider, settings = client_env
    import app.datasource as dsmod

    # the fixture candles end 2026-10-30: test with a fixed "today" so the sample request finds them
    monkeypatch.setattr(dsmod, "now_ist", lambda: pd.Timestamp("2026-11-02 18:00", tz=IST).to_pydatetime())
    fake = _fake_for(provider)
    s.datasource.transport_factory = lambda: fake.transport
    # 1. Yahoo scan first (fixture provider plays Yahoo)
    st = _wait(client, client.post("/api/scan/refresh", json={"universe": "all", "timeframe": "1d"}).json()["scan_id"])
    assert st["state"] == "completed"
    yahoo_file = s.store.path("RWALK", "1d")
    assert yahoo_file.exists() and yahoo_file.parent == settings.cache_dir / "ohlcv" / "1d"
    before = yahoo_file.read_bytes()
    # 2. activation refuses a failing broker, stays on Yahoo
    client.put("/api/data-source/openalgo", json={"api_key": KEY})
    fake.logged_in = False
    r = client.post("/api/data-source/activate", json={"source": "openalgo"})
    assert r.status_code == 409 and "connection test failed" in r.json()["detail"]
    assert client.get("/api/data-source").json()["active"] == "yahoo"
    # 3. broker logged in: switch
    fake.logged_in = True
    r = client.post("/api/data-source/activate", json={"source": "openalgo"})
    assert r.status_code == 200, r.text
    ds = r.json()
    assert ds["active"] == "openalgo" and ds["price_basis"] == PRICE_BASIS_BROKER and ds["educational_use"] is False
    assert ds["cache_folder"].endswith("ohlcv_openalgo") and ds["switch"]["saved_rows"] >= 4
    assert s.scans.tracker.price_basis == PRICE_BASIS_BROKER
    calls = len(provider.calls)
    st = _wait(client, client.post("/api/scan/refresh", json={"universe": "all", "timeframe": "1d"}).json()["scan_id"])
    assert st["state"] == "completed" and get_scan(s.engine, st["scan_id"])["price_basis"] == PRICE_BASIS_BROKER
    assert len(provider.calls) == calls  # nothing from the Yahoo stand-in
    broker_file = s.store.path("RWALK", "1d")
    assert broker_file.parent == settings.cache_dir / "ohlcv_openalgo" / "1d"
    assert broker_file.exists() and yahoo_file.read_bytes() == before  # Yahoo candles untouched
    meta = s.store.meta("RWALK", "1d")
    assert meta["provider"] == "openalgo" and meta["price_basis"] == PRICE_BASIS_BROKER
    chart = client.get("/api/chart", params={"symbol": "RWALK", "timeframe": "1d"})
    assert chart.status_code == 200, chart.text
    assert chart.json()["data_source"]["provider"] == "openalgo" and chart.json()["data_source"]["price_basis"] == PRICE_BASIS_BROKER
    # weekly candles come from the broker's daily candles
    st = _wait(client, client.post("/api/scan/refresh", json={"universe": "all", "timeframe": "1w"}).json()["scan_id"])
    assert st["state"] == "completed"
    wk = s.store.load_current("RWALK", "1wk")
    assert wk is not None and all(t.weekday() == 0 for t in wk.index)
    # 4. back to Yahoo: its saved cache rows come back, no full re-download
    r = client.post("/api/data-source/activate", json={"source": "yahoo"})
    assert r.status_code == 200 and r.json()["active"] == "yahoo" and r.json()["switch"]["restored_rows"] >= 4
    assert s.store.meta("RWALK", "1d")["provider"] == "fixture"
    calls = len(provider.calls)
    st = _wait(client, client.post("/api/scan/refresh", json={"universe": "all", "timeframe": "1d"}).json()["scan_id"])
    assert st["state"] == "completed" and get_scan(s.engine, st["scan_id"])["price_basis"] == PRICE_BASIS_RAW
    full = [c for c in provider.calls[calls:] if c[1] == "1d" and c[2] is not None]
    assert full == [] or all("FAIL1" in c[0] for c in full)  # only the always-failing symbol is retried in full


def test_broker_source_survives_a_restart(tmp_path, calendar, monkeypatch):
    from app.services import Services
    from tests.conftest import NIFTY_CSV, FixtureProvider, fixture_frames, make_settings

    settings = make_settings(tmp_path)
    provider = FixtureProvider(fixture_frames(calendar))
    s = Services(settings, provider=provider)
    s.startup(background=False)
    s.universe.refresh_nifty500(text=NIFTY_CSV, source="fixture")
    fake = _fake_for(provider)
    s.datasource.transport_factory = lambda: fake.transport
    s.datasource.update_openalgo(api_key=KEY)
    import app.datasource as dsmod

    monkeypatch.setattr(dsmod, "now_ist", lambda: pd.Timestamp("2026-11-02 18:00", tz=IST).to_pydatetime())
    s.datasource.activate("openalgo")
    assert s.datasource.active() == "openalgo"
    s.shutdown()
    s2 = Services(settings, provider=FixtureProvider(fixture_frames(calendar)))
    s2.datasource.transport_factory = lambda: fake.transport
    s2.startup(background=False)
    try:
        assert s2.datasource.active() == "openalgo" and s2.store.root.name == "ohlcv_openalgo"
        assert s2.scans.tracker.price_basis == PRICE_BASIS_BROKER
        assert s2.indices.yahoo is s2.yahoo_market and s2.yahoo_market.provider is s2.yahoo_provider  # index intraday stays on Yahoo
    finally:
        s2.shutdown()


def test_activation_refused_while_a_scan_runs(client_env, monkeypatch):
    client, s, provider, settings = client_env
    client.put("/api/data-source/openalgo", json={"api_key": KEY})
    monkeypatch.setattr(s.scans, "active", lambda: [{"scan_id": "x"}])
    r = client.post("/api/data-source/activate", json={"source": "openalgo"})
    assert r.status_code == 409 and "running" in r.json()["detail"]
    r = client.put("/api/data-source/openalgo", json={"clear_key": True})
    assert r.status_code == 200 and r.json()["openalgo"]["api_key_set"] is False
