"""Supertrend (a literal translation of TradingView's ta.supertrend) and the anchored-VWAP
drawing type (docs/charting-tools.md "Anchored VWAP and Supertrend"). Both are chart display
only. Offline fixtures."""

import numpy as np

from app.data.ohlcv import prepare_series
from app.indicators.core import supertrend
from app.synthetic import random_walk
from app.timeutil import parse_iso
from tests.test_api import refresh, wait_scan
from tests.test_drawings_api import fib


def test_supertrend_matches_a_hand_computed_example():
    # period 2, factor 1: ATR = 2, 2.5, 2.25, 2.625 from bar 1; hl2 = 11, 12.5, 13, 11.5
    h = np.array([11, 12, 14, 14, 13], float)
    lo = np.array([9, 10, 11, 12, 10], float)
    c = np.array([10, 11, 13.5, 13, 10.5], float)
    line, trend = supertrend(h, lo, c, period=2, factor=1.0)
    assert np.isnan(line[0]) and np.isnan(trend[0])
    # bar 1: first ATR bar = down (upper band 13); bar 2: close 13.5 > upper 13 -> up, line = lower 10;
    # bar 3: lower ratchets to 10.75; bar 4: close 10.5 < lower 10.75 -> down, line = upper 14.125
    assert line[1:].tolist() == [13.0, 10.0, 10.75, 14.125]
    assert trend[1:].tolist() == [-1.0, 1.0, 1.0, -1.0]


def test_supertrend_warm_up_ratchet_and_no_look_ahead(calendar):
    f = random_walk(400, calendar, seed=11)
    h, lo, c = (f[k].to_numpy(dtype=float) for k in ("high", "low", "close"))
    line, trend = supertrend(h, lo, c, 10, 3.0)
    assert not np.isfinite(line[:9]).any() and np.isfinite(line[9:]).all()
    assert set(np.unique(trend[9:])) == {-1.0, 1.0}  # both trends occur
    for i in range(10, len(c)):
        if trend[i - 1] == trend[i] == 1 and c[i - 1] >= line[i - 1]:
            assert line[i] >= line[i - 1]  # an up trend's stop only rises
        if trend[i - 1] == trend[i] == -1 and c[i - 1] <= line[i - 1]:
            assert line[i] <= line[i - 1]  # a down trend's stop only falls
    # each value depends on the bar and earlier bars only
    for k in (50, 200, 399):
        pl, pt = supertrend(h[:k], lo[:k], c[:k], 10, 3.0)
        assert np.array_equal(pl, line[:k], equal_nan=True) and np.array_equal(pt, trend[:k], equal_nan=True)


def test_indicators_api_serves_supertrend_only_when_asked(client_env):
    client, s, _, _ = client_env
    assert wait_scan(client, refresh(client, timeframe="1d")["scan_id"])["state"] == "completed"
    plain = client.get("/api/indicators", params={"symbol": "RWALK", "timeframe": "1d"}).json()
    assert plain["supertrend"] is None
    r = client.get("/api/indicators", params={"symbol": "RWALK", "timeframe": "1d", "st_period": 10, "st_factor": 2.5}).json()
    st = r["supertrend"]
    assert st["period"] == 10 and st["factor"] == 2.5 and len(st["values"]) == len(st["trend"]) == len(r["times"])
    assert set(st["trend"]) <= {1, -1, None} and st["latest"]["trend"] in (1, -1) and st["status"] == "ok"
    # the same candles as the chart (completed candles up to the cutoff), computed on the whole history
    frame = prepare_series(s.store.load_current("RWALK", "1d"), "RWALK", "1d", parse_iso(r["data_cutoff"]), s.calendar).frame
    exp_line, exp_trend = supertrend(frame["high"].to_numpy(dtype=float), frame["low"].to_numpy(dtype=float), frame["close"].to_numpy(dtype=float), 10, 2.5)
    first = len(frame) - len(r["times"])
    assert st["values"] == [None if not np.isfinite(v) else round(float(v), 4) for v in exp_line[first:]]
    assert st["trend"] == [None if not np.isfinite(v) else int(v) for v in exp_trend[first:]]
    assert client.get("/api/indicators", params={"symbol": "RWALK", "st_period": 1}).status_code == 422
    assert client.get("/api/indicators", params={"symbol": "RWALK", "st_period": 10, "st_factor": 0}).status_code == 422


def test_anchored_vwap_drawing_has_one_anchor(client_env):
    client, _, _, _ = client_env
    one = [{"t": 1767000000, "p": 1000.0}]
    r = client.post("/api/drawings", json=fib("avwap001", drawing_type="avwap", anchors=one, settings=None, color="#E3A33B"))
    assert r.status_code == 201, r.text
    assert r.json()["drawing_type"] == "avwap" and len(r.json()["anchors"]) == 1
    two = [{"t": 1767000000, "p": 1000.0}, {"t": 1768000000, "p": 1000.0}]
    assert client.post("/api/drawings", json=fib("avwap002", drawing_type="avwap", anchors=two, settings=None)).status_code == 422
    items = client.get("/api/drawings", params={"symbol": "RWALK"}).json()["items"]
    assert [d["drawing_id"] for d in items] == ["avwap001"]
