"""Industry group ranking (app/groups.py): group indices, ranks, no look-ahead, breadth,
RS ratings, NSE classification parsing / fetching / storage, API."""

from __future__ import annotations

import time
from datetime import timedelta

import numpy as np
import pandas as pd

from app import groups as gr
from app.config import GroupRankConfig
from app.timeutil import IST, now_ist
from tests.test_api import refresh, wait_scan

CFG = GroupRankConfig()


def _frame(n: int, daily: float, start: float = 100.0, seed: int = 0, noise: float = 0.002) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2023-01-02", periods=n, tz=IST) + pd.Timedelta(hours=9, minutes=15)
    r = daily + rng.normal(0, noise, n)
    r[0] = 0.0
    close = start * np.cumprod(1 + r)
    return pd.DataFrame({"open": close, "high": close * 1.005, "low": close * 0.995, "close": close, "volume": 1e5, "adj_close": close}, index=idx)


def _universe():
    spec = {"UP": 0.002, "FLAT": 0.0, "DOWN": -0.0015}
    stocks, frames = [], {}
    for g, d in spec.items():
        for k in range(3):
            sym = f"{g}{k}"
            stocks.append({"symbol": sym, "company": sym, "groups": {"sector": g, "industry": f"{g}-ind", "basic_industry": None}})
            frames[sym] = _frame(600, d, seed=hash(sym) % 1000)
    return stocks, frames


def test_groups_rank_by_composite_and_breadth():
    stocks, frames = _universe()
    res = gr.compute(stocks, frames, None, CFG)
    rows = {r["name"]: r for r in res["levels"]["sector"]["groups"]}
    assert [rows[g]["rank"] for g in ("UP", "FLAT", "DOWN")] == [1, 2, 3]
    assert rows["UP"]["returns"]["6m"] > 0.2 and rows["DOWN"]["returns"]["6m"] < -0.1
    assert rows["UP"]["breadth"]["above_50"] == 1.0 and rows["DOWN"]["breadth"]["above_50"] == 0.0
    assert rows["UP"]["breadth"]["near_high"] == 1.0 and rows["UP"]["rs_rating"] == 99 and rows["DOWN"]["rs_rating"] == 1
    assert len(rows["UP"]["leaders"]) == 3 and rows["UP"]["leaders"][0]["symbol"].startswith("UP")
    # every basic_industry is missing -> one unclassified group, never ranked
    bi = res["levels"]["basic_industry"]
    assert bi["unclassified"] == 9 and bi["ranked"] == 0 and bi["groups"][0]["rank"] is None
    # stock RS ratings: strongest 99, weakest 1
    ratings = {s: m["rs_rating"] for s, m in res["stocks"].items()}
    assert max(ratings.values()) == 99 and min(ratings.values()) == 1
    assert all(ratings[f"UP{k}"] > ratings[f"DOWN{j}"] for k in range(3) for j in range(3))


def test_equal_weight_index_matches_member_path_and_skips_bad_prints():
    stocks, frames = _universe()
    one = {"UP0": frames["UP0"]}
    grid = gr._days(frames["UP0"].index)
    idx, count, excluded = gr.group_index(one, ["UP0"], grid, 0.4)
    c = frames["UP0"]["close"].to_numpy()
    assert np.allclose(idx.to_numpy() / 100.0, c / c[0]) and excluded == 0 and count.iloc[-1] == 1
    # an unadjusted 1:2 split on one member: the -50 % print is left out of the group index
    split = frames["UP1"].copy()
    split.iloc[400:, :4] /= 2.0
    split["adj_close"] = split["close"]
    both = {"UP0": frames["UP0"], "UP1": split}
    idx2, _, excluded2 = gr.group_index(both, ["UP0", "UP1"], grid, 0.4)
    assert excluded2 == 1 and idx2.iloc[-1] > idx2.iloc[399]  # no -25 % crash in the group


def test_earlier_ranks_use_only_data_up_to_that_day():
    """rank_1w of today's run == the rank a run one week ago produced (no look-ahead)."""
    stocks, frames = _universe()
    # make the order change recently: FLAT jumps in the last 5 sessions
    for k in range(3):
        f = frames[f"FLAT{k}"]
        f.iloc[-5:, :4] *= 1.6
        f["adj_close"] = f["close"]
    cfg = GroupRankConfig(max_daily_move=0.9)
    today = gr.compute(stocks, frames, None, cfg)
    week_ago = gr.compute(stocks, {s: f.iloc[:-5] for s, f in frames.items()}, None, cfg)
    t = {r["name"]: r for r in today["levels"]["sector"]["groups"]}
    w = {r["name"]: r for r in week_ago["levels"]["sector"]["groups"]}
    for g in ("UP", "FLAT", "DOWN"):
        assert t[g]["rank_1w"] == w[g]["rank"]
    assert t["FLAT"]["rank"] < t["FLAT"]["rank_1w"] and t["FLAT"]["change_1w"] > 0


def test_small_groups_listed_not_ranked_and_benchmark():
    stocks, frames = _universe()
    stocks = [s for s in stocks if s["symbol"] != "DOWN2" and s["symbol"] != "DOWN1"]
    bench = frames["FLAT0"]["close"]
    res = gr.compute(stocks, frames, bench, CFG)
    rows = {r["name"]: r for r in res["levels"]["sector"]["groups"]}
    assert rows["DOWN"]["ranked"] is False and rows["DOWN"]["rank"] is None and rows["DOWN"]["with_data"] == 1
    assert rows["UP"]["vs_benchmark"]["6m"] > 0 and res["benchmark_returns"]["6m"] is not None


def test_young_listings_rated_on_available_periods_and_index_starts_at_listing():
    stocks, frames = _universe()
    for k, n in enumerate((150, 150, 150, 100)):  # three listings ~7 months old, one ~5 months old
        sym = f"NEW{k}"
        stocks.append({"symbol": sym, "company": sym, "groups": {"sector": "NEW", "industry": None, "basic_industry": None}})
        frames[sym] = _frame(600, 0.003, seed=50 + k).iloc[-n:]
    res = gr.compute(stocks, frames, None, CFG)
    m = res["stocks"]["NEW0"]
    assert m["returns"]["12m"] is None and m["returns"]["6m"] is not None
    assert m["composite_partial"] is True and m["rs_rating"] is not None
    assert res["stocks"]["UP0"]["composite_partial"] is False
    tiny = res["stocks"]["NEW3"]  # no 6-month return yet: not rated (composite_required)
    assert tiny["composite"] is None and tiny["rs_rating"] is None
    new = {r["name"]: r for r in res["levels"]["sector"]["groups"]}["NEW"]
    # the group index starts the day its first member traded: no flat pre-listing history
    assert new["returns"]["12m"] is None and new["returns"]["6m"] is not None
    assert new["index"][-150] == 100.0 and new["index"][-151] is None
    assert new["ranked"] and new["composite_partial"] is True and new["with_data"] == 4


def test_parse_nse_quote_classification():
    full = {"industryInfo": {"macro": "Energy", "sector": "Oil Gas & Consumable Fuels", "industry": "Petroleum Products", "basicIndustry": "Refineries & Marketing"}}
    assert gr.parse_quote_industry(full) == {"macro": "Energy", "sector": "Oil Gas & Consumable Fuels", "industry": "Petroleum Products", "basic_industry": "Refineries & Marketing"}
    old = {"info": {"industry": " Private  Sector Bank "}, "industryInfo": {}}
    assert gr.parse_quote_industry(old)["basic_industry"] == "Private Sector Bank"
    assert gr.parse_quote_industry({"industryInfo": {"macro": "-", "sector": ""}}) is None
    assert gr.parse_quote_industry([]) is None


class _Resp:
    def __init__(self, status, payload=None):
        self.status_code = status
        self._p = payload
        self.content = b"x" if payload is not None or status != 200 else b""

    def json(self):
        if isinstance(self._p, Exception):
            raise self._p
        return self._p


class _Session:
    def __init__(self, answers):
        self.answers = answers
        self.headers = {}
        self.calls = []

    def get(self, url, timeout=None):
        self.calls.append(url)
        if url == gr.HOME_URL:
            return _Resp(200, {})
        sym = url.split("symbol=")[1]
        a = self.answers.get(sym, _Resp(404))
        if isinstance(a, list):
            return a.pop(0)
        return a

    def close(self):
        pass


def test_fetcher_warms_parses_retries_and_stops(client_env):
    client, s, provider, settings = client_env
    info = {"industryInfo": {"macro": "Financial Services", "sector": "Financial Services", "industry": "Banks", "basicIndustry": "Private Sector Bank"}}
    sess = _Session({"AAA": _Resp(200, info), "BBB": [_Resp(403), _Resp(200, info)], "M%26M": _Resp(200, info)})
    f = gr.NseIndustryFetcher(session_factory=lambda: sess, sleep=lambda x: None)
    res, stopped = f.fetch(["AAA", "BBB", "CCC", "M&M"], spacing=0)
    assert stopped is None and res["AAA"][0]["basic_industry"] == "Private Sector Bank" and res["BBB"][0]["industry"] == "Banks"
    assert res["CCC"] == (None, "not found at NSE") and res["M&M"][0] is not None
    assert sess.calls[0] == gr.HOME_URL and sess.calls.count(gr.HOME_URL) == 2  # re-warmed after the 403
    bad = _Session({k: _Resp(500) for k in "ABCDEFGHIJ"})
    res, stopped = gr.NseIndustryFetcher(session_factory=lambda: bad, sleep=lambda x: None).fetch(list("ABCDEFGHIJ"), spacing=0, stop_after_failures=3)
    assert stopped and len(res) == 3
    # storage: a later failure never erases a classification found earlier
    gr.save_classification(s.engine, {"AAA": (res_a := {**gr.parse_quote_industry(info)}, None)})
    gr.save_classification(s.engine, {"AAA": (None, "HTTP 500")})
    row = gr.load_classification(s.engine)["AAA"]
    assert row["basic_industry"] == "Private Sector Bank" and row["error"] == "HTTP 500" and res_a["industry"] == "Banks"
    now = now_ist()
    have = {"X": {"basic_industry": "B", "fetched_at": (now - timedelta(days=200)).isoformat()}, "Y": {"basic_industry": "B", "fetched_at": now.isoformat()}, "Z": {"basic_industry": None, "fetched_at": (now - timedelta(days=8)).isoformat()}}
    assert gr.due_for_fetch(["X", "Y", "Z", "W"], have, 120, now) == ["X", "Z", "W"]


def test_api_ranks_universe_with_classification(client_env):
    client, s, provider, settings = client_env
    st = wait_scan(client, refresh(client, timeframe="1d")["scan_id"])
    assert st["state"] == "completed"
    # classification for the fixture stocks through a fake NSE session
    answers = {
        "FCHAN": _Resp(200, {"industryInfo": {"sector": "Synthetic", "industry": "Channels", "basicIndustry": "Falling"}}),
        "ATRI": _Resp(200, {"industryInfo": {"sector": "Synthetic", "industry": "Triangles", "basicIndustry": "Ascending"}}),
        "RECT": _Resp(200, {"industryInfo": {"sector": "Synthetic", "industry": "Channels", "basicIndustry": "Boxes"}}),
    }
    s.groups.fetcher = gr.NseIndustryFetcher(session_factory=lambda: _Session(answers), sleep=lambda x: None)
    job = client.post("/api/groups/classification/refresh").json()
    assert job["state"] == "running"
    for _ in range(200):
        if s.groups.cls_job["state"] != "running" and s.groups.job.get("state") != "running":
            break
        time.sleep(0.05)
    cls = client.get("/api/groups/classification").json()
    assert cls["classified"] == 3 and cls["universe"] == 5
    r = client.get("/api/groups", params={"level": "industry"}).json()
    assert r["ready"] and r["config"]["version"] == CFG.version and len(r["config"]["hash"]) == 16
    names = {g["name"]: g for g in r["groups"]}
    assert names["Channels"]["members"] == 2 and names["Unclassified"]["members"] == 2  # RWALK + FAIL1
    assert all(g["rank"] is None for g in r["groups"])  # min_members 3: nothing ranked in the tiny fixture
    sec = client.get("/api/groups", params={"level": "sector"}).json()
    synth = next(g for g in sec["groups"] if g["name"] == "Synthetic")
    assert synth["members"] == 5 and synth["with_data"] == 4 and synth["rank"] == 1
    m = client.get("/api/groups/members", params={"level": "sector", "group": "Synthetic"}).json()
    assert {x["symbol"] for x in m["items"]} == {"FCHAN", "ATRI", "RECT", "RWALK", "FAIL1"} and m["items"][0]["rs_rating"] == 99
    assert client.get("/api/groups/members", params={"level": "sector", "group": "Nope"}).status_code == 404
    rows = client.get("/api/data/status").json()["datasets"]
    assert any(x["key"] == "industry" and "3 of 5" in x["detail"] for x in rows)


def test_input_change_during_a_running_ranking_computes_once_more(client_env):
    """A classification stored while a ranking runs (e.g. the post-scan ranking) must not be
    lost: start() during a computation makes it compute once more, and the job only reports
    done after that, so a poller never sees an idle job with a ranking that predates the change."""
    import threading

    client, s, provider, settings = client_env
    g = s.groups
    for _ in range(400):  # a ranking the fixture's startup may have begun
        if g.job.get("state") != "running":
            break
        time.sleep(0.01)
    gate, entered, calls = threading.Event(), threading.Event(), []

    def computation() -> dict:
        calls.append(len(calls))
        if len(calls) == 1:
            entered.set()
            gate.wait(5)  # the first computation is still running ...
        return {"state": "done", "finished_at": "t", "seconds": 0.0}

    g._compute = computation
    g.start()
    assert entered.wait(5)
    assert g.start(background=False)["state"] == "running"  # ... when the input changes: no second job
    assert g.job["state"] == "running" and len(calls) == 1
    gate.set()
    for _ in range(500):
        if g.job["state"] != "running":
            break
        time.sleep(0.01)
    assert g.job["state"] == "done" and len(calls) == 2  # computed once more, then done
    g.start(background=False)  # idle: an ordinary single computation
    assert len(calls) == 3 and g.job["state"] == "done"
