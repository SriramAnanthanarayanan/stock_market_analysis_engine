"""Corporate actions (app/corpactions.py, docs/corporate-actions.md): NSE subject parsing,
the year-by-year NSE fetch, the Yahoo fallback, merging, the API and the split check hook.
Offline: fake NSE sessions and a fake Yahoo provider."""

from __future__ import annotations

from datetime import date

import pytest

from app import corpactions as ca
from app.timeutil import now_ist


@pytest.mark.parametrize(
    "subject,expected",
    [
        ("Dividend - Rs 2 Per Share", [("dividend", "Div ₹2", None, 2.0)]),
        ("Interim Dividend - Rs 5 Per Share And Special Dividend - Rs 10 Per Share", [("dividend", "Div ₹15", None, 15.0)]),
        ("Annual General Meeting/Dividend - Re 0.50 Per Share", [("dividend", "Div ₹0.5", None, 0.5)]),
        ("Bonus 1:1", [("bonus", "Bonus 1:1", 2.0, None)]),
        ("Bonus 3:2", [("bonus", "Bonus 3:2", 2.5, None)]),
        ("Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share", [("split", "Split FV 10→2", 5.0, None)]),
        ("Face Value Split (Sub-Division) - From Rs 10/- Per Share To Re 1/- Per Share", [("split", "Split FV 10→1", 10.0, None)]),
        ("Consolidation Of Shares From Rs 1/- Per Share To Rs 10/- Per Share", [("consolidation", "Consolidation FV 1→10", 0.1, None)]),
        ("Rights 1:4 @ Premium Rs 90/-", [("rights", "Rights 1:4", None, None)]),
        ("Demerger", [("demerger", "Demerger", None, None)]),
        ("Buy Back", [("buyback", "Buyback", None, None)]),
        ("Dividend - 40%", [("dividend", "Div 40%", None, None)]),
        ("Bonus 1:1 And Dividend - Rs 5 Per Share", [("bonus", "Bonus 1:1", 2.0, None), ("dividend", "Div ₹5", None, 5.0)]),
        ("Annual General Meeting", []),
        ("Interest Payment", []),
        (None, []),
    ],
)
def test_parse_nse_subjects(subject, expected):
    assert [(a["kind"], a["label"], a["factor"], a["amount"]) for a in ca.parse_subject(subject)] == expected


def _row(sym, subject, ex, series="EQ", rec="-"):
    return {"symbol": sym, "series": series, "ind": "-", "faceVal": "10", "subject": subject, "exDate": ex, "recDate": rec, "comp": f"{sym} Ltd", "isin": "INE000000000"}


def test_normalize_skips_sme_missing_dates_and_duplicates():
    raw = [
        _row("AAA", "Bonus 1:1", "12-Mar-2024", rec="12-Mar-2024"),
        _row("AAA", "Bonus 1:1", "12-Mar-2024"),  # listed twice by NSE
        _row("SMEX", "Dividend - Rs 1 Per Share", "01-Apr-2024", series="SM"),
        _row("BBB", "Dividend - Rs 3 Per Share", "-"),
        _row("CCC", "Annual General Meeting", "05-Jun-2024"),
        {"symbol": "DDD", "subject": "Dividend - Rs 4 Per Share", "exDate": "2024-07-01"},
    ]
    rows = ca.normalize_nse({"data": raw})
    assert [(r["symbol"], r["ex_date"], r["kind"], r["record_date"]) for r in rows] == [("AAA", "2024-03-12", "bonus", "2024-03-12"), ("DDD", "2024-07-01", "dividend", None)]
    assert ca.normalize_nse("not a list") == []


class _Resp:
    def __init__(self, status, payload=None, raw=None):
        self.status_code = status
        self._p = payload
        self._raw = raw

    def json(self):
        if self._raw is not None:
            raise ValueError("no json")
        return self._p


class _Session:
    def __init__(self, answers):
        self.answers = answers  # year -> list of responses / one response
        self.headers = {}
        self.calls = []

    def get(self, url, timeout=None):
        self.calls.append(url)
        if url == ca.HOME_URL:
            return _Resp(200, {})
        year = int(url.split("from_date=01-01-")[1][:4])
        a = self.answers.get(year, _Resp(200, []))
        if isinstance(a, list):
            return a.pop(0)
        return a

    def close(self):
        pass


def test_fetcher_warms_rewarms_and_reports_html():
    sess = _Session({2024: [_Resp(403), _Resp(200, [_row("AAA", "Bonus 1:1", "12-Mar-2024")])], 2023: _Resp(200, raw="<html>")})
    f = ca.NseCorpActionFetcher(session_factory=lambda: sess)
    assert f.fetch(date(2024, 1, 1), date(2024, 12, 31))[0]["symbol"] == "AAA"
    assert sess.calls.count(ca.HOME_URL) == 2 and "from_date=01-01-2024&to_date=31-12-2024" in sess.calls[1]
    with pytest.raises(ca.CorpActionError, match="not JSON"):
        f.fetch(date(2023, 1, 1), date(2023, 12, 31))


def test_update_year_by_year_refreshes_recent_years_and_stops_on_empty_history(services_env):
    s, _ = services_env
    this = now_ist().year
    answers = {
        this: _Resp(200, [_row("AAA", "Dividend - Rs 5 Per Share", f"20-Dec-{this}")]),
        this - 1: _Resp(200, [_row("AAA", "Bonus 1:1", f"12-Mar-{this - 1}"), _row("BBB", "Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share", f"02-Feb-{this - 1}")]),
        this - 2: _Resp(200, [_row("AAA", "Dividend - Rs 2 Per Share", f"01-Aug-{this - 2}")]),
    }
    sess = _Session(answers)
    svc = ca.CorporateActionsService(s, fetcher=ca.NseCorpActionFetcher(session_factory=lambda: sess), first_year=this - 10, spacing_s=0)
    job = svc.start_update(background=False)
    assert job["state"] == "done" and job["years"] == [this, this - 1, this - 2, this - 3, this - 4]  # two empty years end the history
    assert svc.nse_years() == [this - 4, this - 3, this - 2, this - 1, this]
    aaa = svc.actions("AAA")
    assert [(r["ex_date"], r["kind"], r["label"]) for r in aaa] == [(f"{this - 2}-08-01", "dividend", "Div ₹2"), (f"{this - 1}-03-12", "bonus", "Bonus 1:1"), (f"{this}-12-20", "dividend", "Div ₹5")]
    assert [(a["ex_date"], a["factor"]) for a in s.split_actions("BBB")] == [(date(this - 1, 2, 2), 5.0)]
    # second run: only the current and the previous year again; a withdrawn action disappears
    answers[this - 1] = _Resp(200, [_row("AAA", "Bonus 1:1", f"12-Mar-{this - 1}")])
    sess.calls.clear()
    svc.start_update(background=False)
    years = sorted({int(u.split("from_date=01-01-")[1][:4]) for u in sess.calls if "from_date" in u})
    assert years == [this - 1, this]
    assert s.split_actions("BBB") == [] and s.split_actions("AAA")[0]["factor"] == 2.0
    # NSE blocked: two failed years stop the update with the reason
    bad = _Session({y: _Resp(503) for y in range(this - 20, this + 1)})
    svc2 = ca.CorporateActionsService(s, fetcher=ca.NseCorpActionFetcher(session_factory=lambda: bad), first_year=this - 10, spacing_s=0)
    job = svc2.start_update(background=False, force=True)
    assert job["state"] == "error" and "HTTP 503" in job["error"]
    assert svc.nse_years()  # earlier years stay stored


class _Yahoo:
    def __init__(self):
        self.calls = 0

    def splits(self, symbol):
        self.calls += 1
        return {date(2021, 5, 10): 2.0}

    def dividends(self, symbol):
        return {date(2022, 7, 1): 1.25, date(2021, 5, 11): 0.5}


def test_yahoo_fallback_only_without_nse_and_merge_prefers_nse(services_env):
    s, _ = services_env
    y = _Yahoo()
    s.yahoo_provider = y
    svc = s.corp_actions
    rows = svc.actions("AAA")
    assert [(r["ex_date"], r["kind"], r["source"]) for r in rows] == [("2021-05-10", "split", "yahoo"), ("2021-05-11", "dividend", "yahoo"), ("2022-07-01", "dividend", "yahoo")]
    svc.actions("AAA")
    assert y.calls == 1  # cached for 30 days
    # NSE list stored: no more Yahoo calls; NSE wins within 3 days, Yahoo fills the rest
    ca.store_year(s.engine, 2021, ca.normalize_nse([_row("AAA", "Bonus 1:1", "11-May-2021")]))
    assert svc.actions("BBB") == []
    merged = svc.actions("AAA")
    assert y.calls == 1
    assert [(r["ex_date"], r["kind"], r["source"]) for r in merged] == [("2021-05-11", "bonus", "nse"), ("2021-05-11", "dividend", "yahoo"), ("2022-07-01", "dividend", "yahoo")]


def test_api_markers_upcoming_and_data_status(client_env):
    client, s, provider, settings = client_env
    this = now_ist().year
    ca.store_year(s.engine, this - 1, ca.normalize_nse([_row("FCHAN", "Bonus 1:1", f"12-Mar-{this - 1}"), _row("FCHAN", "Dividend - Rs 3 Per Share", f"01-Aug-{this - 1}")]))
    ca.store_year(s.engine, this + 1, ca.normalize_nse([_row("FCHAN", "Dividend - Rs 4 Per Share", f"10-Jan-{this + 1}")]))
    r = client.get("/api/corporate-actions", params={"symbol": "fchan"}).json()
    assert r["symbol"] == "FCHAN" and [a["label"] for a in r["actions"]] == ["Bonus 1:1", "Div ₹3"] and r["actions"][0]["factor"] == 2.0
    assert [a["label"] for a in r["upcoming"]] == ["Div ₹4"] and r["sources"] == ["nse"]
    st = client.get("/api/corporate-actions/status").json()
    assert st["nse_actions"] == 3 and st["nse_years"] == [this - 1, this + 1]
    rows = client.get("/api/data/status").json()["datasets"]
    row = next(x for x in rows if x["key"] == "corp_actions")
    assert row["status"] == "ok" and "3 NSE actions" in row["detail"]
