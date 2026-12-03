"""Delivery % of every NSE stock (app/delivery.py, docs/delivery.md).

Offline: synthetic NSE equity bhavcopies (tests/fixtures_fno.py) through FakeFetcher;
never the network or the real database."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from app import delivery as dl
from app.fno.fetch import eq_url, raw_path
from app.timeutil import IST
from tests.fixtures_fno import FakeFetcher, archive, sessions

END = date(2026, 3, 27)

HEAD = "SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE, CLOSE_PRICE, AVG_PRICE, TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES, DELIV_QTY, DELIV_PER"


def _eq(d: date, rows: list[tuple[str, str, float, int, int | None]]) -> str:
    out = [HEAD]
    for sym, series, close, vol, dq in rows:
        q, p = ("-", "-") if dq is None else (str(dq), f"{100.0 * dq / vol:.2f}")
        out.append(f"{sym}, {series}, {d:%d-%b-%Y}, {close}, {close}, {close}, {close}, {close}, {close}, {close}, {vol}, 1.0, 10, {q}, {p}")
    return "\n".join(out) + "\n"


def test_parse_keeps_eq_be_bz_missing_never_zero_and_checks_the_date():
    d = date(2026, 3, 27)
    text = _eq(d, [("AAA", "EQ", 100.0, 1000, 400), ("AAA", "BE", 1.0, 5, 5), ("NEWIPO", "BE", 50.0, 200, 200), ("SUSP", "BZ", 3.0, 10, 10), ("SMEX", "SM", 9.0, 100, 100), ("ZZZ", "EQ", 7.5, 50, None)])
    df = dl.parse_delivery(text, d).set_index("symbol")
    assert sorted(df.index) == ["AAA", "NEWIPO", "SUSP", "ZZZ"]  # SME series left out
    assert df.loc["AAA", "series"] == "EQ" and df.loc["AAA", "deliv_per"] == 40.0 and df.loc["AAA", "volume"] == 1000
    assert df.loc["NEWIPO", "series"] == "BE" and df.loc["NEWIPO", "deliv_per"] == 100.0
    assert df["deliv_qty"].isna()["ZZZ"] and df["deliv_per"].isna()["ZZZ"] and df.loc["ZZZ", "volume"] == 50
    with pytest.raises(dl.DeliveryParseError, match="not 2026-03-26"):
        dl.parse_delivery(text, date(2026, 3, 26))
    with pytest.raises(dl.DeliveryParseError, match="DELIV_PER"):
        dl.parse_delivery("SYMBOL,SERIES,TTL_TRD_QNTY,DELIV_QTY\nA,EQ,1,1\n", d)


def test_fno_ingest_stores_delivery_of_every_stock_without_a_second_download(services_env, calendar):
    s, _ = services_env
    days = sessions(calendar, END, n=5)
    files, m = archive(calendar, days)
    s.fno.fetcher = FakeFetcher(files)
    s.fno.latest_session = lambda now=None: END
    s.fno.backfill_sessions = len(days)
    s.delivery.fetcher = FakeFetcher({})
    s.fno.start_update(background=False)
    known = dl.sessions(s.engine)
    assert sorted(known) == [d.isoformat() for d in days] and all(v["status"] == "ok" for v in known.values())
    rows = dl.load(s.engine, dates=[END.isoformat()]).set_index("symbol")
    assert "ZZZ" in rows.index and rows.loc["ZZZ", "volume"] == 10 and rows["deliv_per"].isna()["ZZZ"]  # not an F&O stock: stored too
    assert rows.loc["AAA", "series"] == "EQ" and rows.loc["AAA", "deliv_per"] == 60.0 and rows.loc["AAA", "volume"] == 300_000
    # the delivery backfill now finds every session stored: nothing is fetched
    s.delivery.latest_session = lambda now=None: END
    s.delivery.backfill_sessions = len(days)
    job = s.delivery.start_update(background=False, sessions_n=len(days))
    assert job["state"] == "done" and job["total"] == 0 and s.delivery.fetcher.calls == []


def test_backfill_reads_the_cache_downloads_the_rest_and_marks_missing(services_env, calendar):
    s, _ = services_env
    days = sessions(calendar, END, n=6)
    files, m = archive(calendar, days)
    eq_files = {eq_url(d): files[eq_url(d)] for d in days[1:]}  # the oldest session: no file at NSE
    cached = days[-1]
    p = raw_path(s.delivery.raw_root, "eq", cached)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(files[eq_url(cached)])
    s.delivery.fetcher = FakeFetcher(eq_files)
    s.delivery.latest_session = lambda now=None: END
    s.delivery._recent = lambda d: False
    job = s.delivery.start_update(background=False, sessions_n=len(days))
    assert job["state"] == "done" and job["counts"] == {"ok": 5, "missing": 1}
    assert eq_url(cached) not in s.delivery.fetcher.calls  # read from the shared raw cache
    assert raw_path(s.delivery.raw_root, "eq", days[2]).exists()  # downloads land in the shared cache
    known = dl.sessions(s.engine)
    assert known[days[0].isoformat()]["status"] == "missing"
    # a stale file (DATE1 of another day) is refused, never stored under the wrong date
    s.delivery.fetcher = FakeFetcher({eq_url(date(2026, 3, 30)): files[eq_url(END)]})
    s.delivery.latest_session = lambda now=None: date(2026, 3, 30)
    assert s.delivery.ingest(date(2026, 3, 30)) == "error"
    assert "not 2026-03-30" in dl.sessions(s.engine)["2026-03-30"]["error"]
    assert dl.load(s.engine, dates=["2026-03-30"]).empty
    st = s.delivery.status()
    assert st["sessions"] == 5 and st["first"] == days[1].isoformat() and st["last"] == END.isoformat() and st["errors"][-1]["date"] == "2026-03-30"


def _store(s, rows_by_day: dict[date, list[tuple[str, str, float, int, int | None]]]) -> None:
    for d, rows in rows_by_day.items():
        s.delivery.store_text(d, _eq(d, rows))


def test_series_daily_weekly_and_screen(services_env, calendar):
    s, _ = services_env
    days = sessions(calendar, END, n=25)
    data = {}
    for i, d in enumerate(days):
        last = d == END
        aaa_vol, aaa_dq = (3000, 2400) if last else (1000, 400)  # 40 % -> 80 %, 6x deliverable
        data[d] = [("AAA", "EQ", 100.0 + i, aaa_vol, aaa_dq), ("BBB", "EQ", 50.0, 1000, 500), ("NEWIPO", "BE", 20.0, 100, 100)]
    data[days[-3]][1] = ("BBB", "EQ", 50.0, 1000, None)  # NSE printed "-"
    _store(s, data)
    s.delivery.latest_session = lambda now=None: END
    d1 = s.delivery.series("AAA", "1d")
    pts = d1["points"]
    assert len(pts) == 25 and pts[-1]["date"] == END.isoformat()
    assert pts[-1]["t"] == int(datetime(2026, 3, 27, 9, 15, tzinfo=IST).timestamp())
    assert pts[-1]["deliv_per"] == 80.0 and pts[-1]["avg_prev"] == 40.0  # the average excludes the session itself
    # weekly: sum(deliverable) / sum(traded) of the week's sessions (Monday label)
    w = s.delivery.series("BBB", "1w")["points"]
    week = [p for p in w if p["week"] == (days[-3] - timedelta(days=days[-3].weekday())).isoformat()][0]
    assert week["deliv_per"] == 50.0 and week["sessions"] == sum(1 for d in days if d - timedelta(days=d.weekday()) == date.fromisoformat(week["week"])) - 1
    assert w[-1]["complete"] is True  # 27-Mar-2026 is a Friday
    assert s.delivery.series("NEWIPO", "1w")["points"][-1]["t2t"] is True
    # screen: latest session vs the previous 20
    s.universe.members = lambda universe, asof: SimpleNamespace(stocks=[SimpleNamespace(symbol=x, company=f"{x} Ltd") for x in ("AAA", "BBB", "NEWIPO", "NOROW")])
    sc = s.delivery.screen("all", 20)
    items = {x["symbol"]: x for x in sc["items"]}
    assert sc["asof"] == END.isoformat() and sc["without_row"] == 1 and sc["members"] == 4
    a = items["AAA"]
    assert a["deliv_per"] == 80.0 and a["avg_deliv_per"] == 40.0 and a["deliv_per_change"] == 40.0
    assert a["deliv_qty_ratio"] == 6.0 and a["volume_ratio"] == 3.0 and a["history"] == 20
    assert a["deliv_per_5d"] == round(100 * (2400 + 4 * 400) / (3000 + 4 * 1000), 2)
    assert round(a["change_pct"], 6) == round((124.0 / 123.0 - 1) * 100, 6)
    assert items["NEWIPO"]["t2t"] is True and items["BBB"]["deliv_per"] == 50.0
    # rows after the latest completed session are never used (no look-ahead)
    _store(s, {date(2026, 3, 30): [("AAA", "EQ", 1.0, 10, 10)]})
    assert s.delivery.screen("all", 20)["asof"] == END.isoformat() and s.delivery.series("AAA")["last"] == END.isoformat()


def test_delivery_api_and_data_status(client_env, calendar):
    client, s, provider, settings = client_env
    days = sessions(calendar, END, n=3)
    _store(s, {d: [("FCHAN", "EQ", 10.0, 1000, 300 + 100 * i)] for i, d in enumerate(days)})
    s.delivery.latest_session = lambda now=None: END
    st = client.get("/api/delivery/status").json()
    assert st["sessions"] == 3 and st["last"] == END.isoformat()
    ser = client.get("/api/delivery/series", params={"symbol": "fchan"}).json()
    assert [p["deliv_per"] for p in ser["points"]] == [30.0, 40.0, 50.0]
    sc = client.get("/api/delivery/screen", params={"universe": "nifty500", "avg_sessions": 2}).json()
    f = next(x for x in sc["items"] if x["symbol"] == "FCHAN")
    assert f["avg_deliv_per"] == 35.0 and f["deliv_qty_ratio"] == round(500 / 350, 2)
    assert client.get("/api/delivery/screen", params={"universe": "nope"}).status_code == 422
    rows = client.get("/api/data/status").json()["datasets"]
    row = next(x for x in rows if x["key"] == "delivery")
    assert "3 sessions" in row["detail"] and row["status"] in ("ok", "stale")
