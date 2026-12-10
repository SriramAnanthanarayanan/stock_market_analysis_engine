"""Offline demo server with SYNTHETIC data, for UI verification without network access.

    python scripts/synthetic_demo.py [--port 8031] [--data-dir <dir>]

Everything is synthetic (fixtures, not market data): a small universe with a
VCP breakout that is also a fresh 10-day breakout + Marubozu + volume shock, a
VCP near its pivot, a 52-week breakout, channel / triangle / rectangle bands and
random walks, plus the fake NSE index history used by the tests. The database
and cache live in ``--data-dir`` (default: a new temporary directory) - never in
backend/data or backend/cache. Scans 1D, 1W and 1H run at startup.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
import threading
import time
from pathlib import Path

import numpy as np
import pandas as pd

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.data.calendar import NSECalendar  # noqa: E402
from app.indices.data import resample_weekly  # noqa: E402
from app.synthetic import POSITIVE, band_series, intraday_index, random_walk, with_index  # noqa: E402
from app.synthetic_vcp import VCPSpec, vcp_frame  # noqa: E402
from tests.conftest import FixtureProvider, make_settings  # noqa: E402
from tests.fixtures_adv import combo_frame  # noqa: E402
from tests.fixtures_e2 import FakeHistory, catalogue  # noqa: E402

UNIVERSE = [
    ("RWALK", "Synthetic VCP Breakout Ltd.", True),
    ("VCPNEAR", "Synthetic VCP Near Pivot Ltd.", True),
    ("BREAK52", "Synthetic 52-Week Breakout Ltd.", False),
    ("FCHAN", "Synthetic Falling Channel Ltd.", True),
    ("ATRI", "Synthetic Ascending Triangle Ltd.", False),
    ("RECT", "Synthetic Rectangle Ltd.", True),
    ("WALKA", "Synthetic Walk A Ltd.", True),
    ("WALKB", "Synthetic Walk B Ltd.", False),
    ("WALKC", "Synthetic Walk C Ltd.", True),
    ("WALKD", "Synthetic Walk D Ltd.", False),
    ("VCP4T", "Synthetic Four-Contraction VCP Ltd.", True),
    ("SETUP10", "Synthetic About-to-Break-Out Ltd.", True),
    ("IPONEW", "Synthetic IPO Breakout Ltd.", False),
    ("IPOBASE", "Synthetic IPO Base Ltd.", False),
    ("MULTI10", "Synthetic Ten-Year Breakout Ltd.", True),
    ("MULTI2", "Synthetic Earlier Multi-Year Breakout Ltd.", False),
]
# industries mapped to sector indices of the fixture catalogue (sector-strength evidence)
INDUSTRY = {"RWALK": "Information Technology", "VCPNEAR": "Metals & Mining", "VCP4T": "Information Technology", "SETUP10": "Metals & Mining"}
IPO_SYMBOLS = ("IPONEW", "IPOBASE")
# SYNTHETIC NSE industry classification (macro, sector, industry, basic industry) for the
# industry group ranking; IPOBASE stays unclassified on purpose (the "Unclassified" group).
_IT = ("Information Technology", "Information Technology", "IT - Software")
_STEEL = ("Commodities", "Metals & Mining", "Ferrous Metals")
_BANK = ("Financial Services", "Financial Services", "Banks")
_CAPG = ("Industrials", "Capital Goods", "Industrial Products")
DEMO_CLASSIFICATION = {
    "RWALK": (*_IT, "Computers - Software & Consulting"),
    "VCP4T": (*_IT, "Computers - Software & Consulting"),
    "WALKA": (*_IT, "IT Enabled Services"),
    "VCPNEAR": (*_STEEL, "Iron & Steel"),
    "SETUP10": (*_STEEL, "Iron & Steel"),
    "WALKB": (*_STEEL, "Iron & Steel"),
    "FCHAN": (*_BANK, "Private Sector Bank"),
    "ATRI": (*_BANK, "Private Sector Bank"),
    "RECT": (*_BANK, "Private Sector Bank"),
    "WALKC": (*_BANK, "Public Sector Bank"),
    "BREAK52": (*_CAPG, "Industrial Products"),
    "MULTI10": (*_CAPG, "Industrial Products"),
    "MULTI2": (*_CAPG, "Industrial Products"),
    "WALKD": (*_CAPG, "Heavy Electrical Equipment"),
    "IPONEW": (*_CAPG, "Industrial Products"),
}


def _prepend_history(f: pd.DataFrame, cal: NSECalendar, bars: int, seed: int) -> pd.DataFrame:
    """Older random-walk history ending at the series' first close (keeps the pattern at the end)."""
    from app.synthetic import trading_day_index

    rng = np.random.default_rng(seed)
    first = float(f["close"].iloc[0])
    rets = rng.normal(0, 0.012, bars)
    path = first / np.exp(np.cumsum(rets[::-1]))[::-1]
    o = np.concatenate([[path[0]], path[:-1]])
    spread = np.abs(rng.normal(0, 0.006, bars)) * path
    old = pd.DataFrame({"open": o, "high": np.maximum(o, path) + spread, "low": np.minimum(o, path) - spread, "close": path, "volume": 1e5 * (1 + 0.3 * rng.random(bars))})
    out = pd.concat([old, f.reset_index(drop=True)], ignore_index=True)
    out.index = trading_day_index(len(out), cal)
    out.index.name = "ts"
    return out


def break52(cal: NSECalendar) -> pd.DataFrame:
    f = random_walk(700, cal, seed=21, vol=0.01).copy()
    hi = float(f["high"].iloc[-253:-1].max())
    o = float(f["close"].iloc[-2])
    c = hi * 1.03
    f.iloc[-1, f.columns.get_loc("open")] = o
    f.iloc[-1, f.columns.get_loc("close")] = c
    f.iloc[-1, f.columns.get_loc("high")] = c * 1.002
    f.iloc[-1, f.columns.get_loc("low")] = min(o, c) * 0.995
    f.iloc[-1, f.columns.get_loc("volume")] = float(f["volume"].iloc[-21:-1].mean()) * 2.6
    return f


def setup10(cal: NSECalendar) -> pd.DataFrame:
    """A walk that ends in a quiet 12-session base (SignalConfig 1.3.0: the 10-day level must be a
    base); the latest candle closes 0.3 % under the base's high (about to break out)."""
    f = random_walk(700, cal, seed=41, vol=0.012).copy()
    i = len(f) - 1
    p0 = float(f["close"].iloc[i - 13])
    for k, j in enumerate(range(i - 12, i)):
        c_j = p0 * (1 + 0.004 * (1 if k % 2 else -1))
        f.iloc[j, f.columns.get_loc("open")] = p0
        f.iloc[j, f.columns.get_loc("close")] = c_j
        f.iloc[j, f.columns.get_loc("high")] = max(p0, c_j) * 1.003
        f.iloc[j, f.columns.get_loc("low")] = min(p0, c_j) * 0.997
    hi = float(f["high"].iloc[i - 10 : i].max())
    o = float(f["close"].iloc[i - 1])
    c = hi * 0.997
    f.iloc[i, f.columns.get_loc("open")] = c * 0.996
    f.iloc[i, f.columns.get_loc("close")] = c
    f.iloc[i, f.columns.get_loc("high")] = c * 1.0005
    f.iloc[i, f.columns.get_loc("low")] = c * 0.993
    return f


def frames(cal: NSECalendar) -> dict[tuple[str, str], pd.DataFrame]:
    from app.synthetic_ipo import IPOSpec, ipo_frame
    from app.synthetic_multiyear import BREAKOUT, DEFAULT_SEGMENTS, MultiYearSpec, multiyear_frame

    four = dict(depths=(28, 15, 8, 4), recover=(0.99, 0.99, 0.99, 0.985), down_bars=(8, 6, 4, 3), up_bars=(8, 6, 5, 4), volumes=(1e5, 0.8e5, 0.6e5, 0.4e5))
    daily = {
        "RWALK": _prepend_history(combo_frame(cal), cal, 900, 1),
        "VCPNEAR": _prepend_history(vcp_frame(VCPSpec(), cal), cal, 900, 2),
        "BREAK52": break52(cal),
        "FCHAN": _prepend_history(band_series(POSITIVE["falling_channel"], cal), cal, 600, 3),
        "ATRI": _prepend_history(band_series(POSITIVE["ascending_triangle"], cal), cal, 600, 4),
        "RECT": _prepend_history(band_series(POSITIVE["rectangle"], cal), cal, 600, 5),
        "WALKA": random_walk(1500, cal, seed=31),
        "WALKB": random_walk(1500, cal, seed=32, vol=0.02),
        "WALKC": random_walk(1500, cal, seed=33),
        "WALKD": random_walk(1500, cal, seed=34, vol=0.015),
        "VCP4T": _prepend_history(vcp_frame(VCPSpec(**four), cal), cal, 900, 6),
        "SETUP10": setup10(cal),
        "IPONEW": ipo_frame(IPOSpec(tail=[(125.0, 3.0, 3.0e6)]), cal),
        "IPOBASE": ipo_frame(IPOSpec(tail=[(118.5, 1.0, 0.5e6), (119.0, 1.0, 0.5e6)]), cal),
        # a ~10-year base broken 3 sessions ago; an ~8-year base broken ~2.8 years ago and an advance since
        "MULTI10": multiyear_frame(MultiYearSpec(tail=BREAKOUT + [(105.0, 1.5, 1.0e6)] * 3), cal),
        "MULTI2": multiyear_frame(MultiYearSpec(segments=DEFAULT_SEGMENTS[:5], tail=BREAKOUT + [(104.0 + k * 0.1, 1.5, 1.0e6) for k in range(1, 700)]), cal),
    }
    out: dict[tuple[str, str], pd.DataFrame] = {}
    for sym, d in daily.items():
        out[(sym, "1d")] = d
        out[(sym, "1wk")] = resample_weekly(d)
        tail = d.iloc[-700:]
        out[(sym, "1h")] = with_index(tail, intraday_index(len(tail), cal))
    return out


def delivery_texts(fr: dict[tuple[str, str], pd.DataFrame], sessions: int = 120) -> dict:
    """SYNTHETIC NSE full equity bhavcopies (sec_bhavdata_full format) of the last sessions:
    traded quantity = the candle volume, delivery % = a seeded random walk per stock, with a
    delivery spike on the latest session for BREAK52 / SETUP10 and IPOBASE in the BE
    (trade-for-trade) series."""
    rng = np.random.default_rng(7)
    daily = {sym: df for (sym, iv), df in fr.items() if iv == "1d"}
    days = sorted({ts.date() for df in daily.values() for ts in df.index[-sessions:]})[-sessions:]
    level = {sym: float(rng.uniform(30, 60)) for sym in daily}
    head = "SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE, CLOSE_PRICE, AVG_PRICE, TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES, DELIV_QTY, DELIV_PER"
    by_day: dict = {d: [head] for d in days}
    for sym, df in sorted(daily.items()):
        bars = {ts.date(): r for ts, r in zip(df.index, df.itertuples())}
        for i, d in enumerate(days):
            r = bars.get(d)
            if r is None or not np.isfinite(r.volume):
                continue
            level[sym] = float(np.clip(level[sym] + rng.normal(0, 4), 12, 88))
            dp = level[sym]
            if d == days[-1] and sym in ("BREAK52", "SETUP10"):
                dp = 84.0 if sym == "BREAK52" else 71.0
            series = "BE" if sym == "IPOBASE" else "EQ"
            if series == "BE":
                dp = 100.0
            vol = int(r.volume)
            dq = int(round(vol * dp / 100))
            by_day[d].append(f"{sym}, {series}, {d:%d-%b-%Y}, {r.close:.2f}, {r.open:.2f}, {r.high:.2f}, {r.low:.2f}, {r.close:.2f}, {r.close:.2f}, {r.close:.2f}, {vol}, 1.00, 100, {dq}, {100.0 * dq / vol if vol else 0:.2f}")
    return {d: "\n".join(lines) + "\n" for d, lines in by_day.items()}


# SYNTHETIC corporate actions (NSE corporates-corporateActions format): (symbol, sessions back
# from the latest candle (negative: calendar days after today = announced), NSE subject text)
DEMO_CORP_ACTIONS = [
    ("RWALK", 420, "Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 5/- Per Share"),
    ("RWALK", 260, "Dividend - Rs 2.50 Per Share"),
    ("RWALK", 40, "Interim Dividend - Rs 3 Per Share"),
    ("RWALK", -12, "Bonus 1:1"),
    ("FCHAN", 300, "Bonus 1:1"),
    ("FCHAN", 120, "Dividend - Rs 4 Per Share"),
    ("FCHAN", 60, "Rights 1:5 @ Premium Rs 50/-"),
    ("BREAK52", 90, "Buy Back"),
    ("BREAK52", 30, "Annual General Meeting/Dividend - Rs 1 Per Share"),
]


def corp_action_rows(fr: dict[tuple[str, str], pd.DataFrame]) -> dict[int, list[dict]]:
    """SYNTHETIC NSE corporate-action rows by ex-date year; past ex-dates are sessions of the
    synthetic daily histories, announced ones fall on a weekday after today."""
    from datetime import timedelta

    from app.timeutil import now_ist

    out: dict[int, list[dict]] = {}
    for sym, back, subject in DEMO_CORP_ACTIONS:
        idx = fr[(sym, "1d")].index
        if back > 0:
            if len(idx) <= back:
                continue
            d = idx[-back].date()
        else:
            d = now_ist().date() + timedelta(days=-back)
            while d.weekday() >= 5:
                d += timedelta(days=1)
        out.setdefault(d.year, []).append({"symbol": sym, "series": "EQ", "subject": subject, "exDate": d.strftime("%d-%b-%Y"), "recDate": d.strftime("%d-%b-%Y")})
    return out


def universe_csv() -> tuple[str, str]:
    lines = ["Company Name,Industry,Symbol,Series,ISIN Code"] + [f"{c},{INDUSTRY.get(s, 'Synthetic')},{s},EQ,INE{i:09d}" for i, (s, c, _) in enumerate(UNIVERSE)]
    fno = ["UNDERLYING                          ,SYMBOL    ,NOV-26     ,DEC-26     ,JAN-27", "Derivatives on Individual Securities,Symbol    ,NOV-26     ,DEC-26     ,JAN-27"]
    fno += [f"{c.upper():36},{s:10},500        ,500        ,500" for s, c, f in UNIVERSE if f]
    return "\n".join(lines) + "\n", "\n".join(fno) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8031)
    ap.add_argument("--data-dir", type=Path, default=None)
    ap.add_argument("--fake-openalgo-port", type=int, default=0, help="also serve a SYNTHETIC fake OpenAlgo server on this port (data-source UI checks)")
    args = ap.parse_args()
    import uvicorn

    from app.main import create_app

    root = args.data_dir or Path(tempfile.mkdtemp(prefix="pas-demo-"))
    root.mkdir(parents=True, exist_ok=True)
    cal = NSECalendar.load(BACKEND / "data" / "nse_holidays.json")
    settings = make_settings(root, port=args.port)
    app = create_app(settings, provider=FixtureProvider(frames(cal)), background=False, index_history=FakeHistory(cal))
    s = app.state.services
    if args.fake_openalgo_port:
        from app.fake_openalgo import FakeOpenAlgo, serve

        fr = frames(cal)
        fake = FakeOpenAlgo(
            {sym: df for (sym, iv), df in fr.items() if iv == "1d"},
            {sym: df for (sym, iv), df in fr.items() if iv == "1h"},
            api_key="demo-openalgo-key-0001",
            broker="fakebroker",
        )
        serve(fake, args.fake_openalgo_port)
        print(f"[demo] SYNTHETIC fake OpenAlgo on http://127.0.0.1:{args.fake_openalgo_port} (API key demo-openalgo-key-0001)", flush=True)
    nifty, fno = universe_csv()

    def boot() -> None:
        time.sleep(1.0)
        # candle files of an older demo run in the other format (CSV -> Parquet), as at app start
        job = s.storage.start_conversion(background=False)
        if job.get("converted") or job.get("failed"):
            print(f"[demo] candle cache: {job.get('converted')} files converted to {job.get('target')}, {job.get('failed')} failed", flush=True)
        if not s.universe.has_snapshot("nifty500"):
            s.universe.refresh_nifty500(text=nifty, source="synthetic-demo")
            s.universe.refresh_fno(text=fno, source="synthetic-demo")
        # official listing dates of the two synthetic IPOs (the NSE equity list format)
        fr = frames(cal)
        eq = "SYMBOL,NAME OF COMPANY, SERIES, DATE OF LISTING\n" + "".join(f"{sym},{sym} Ltd,EQ,{fr[(sym, '1d')].index[0].strftime('%d-%b-%Y').upper()}\n" for sym in IPO_SYMBOLS)
        s.universe.refresh_listing_dates(text=eq, source="synthetic-demo", min_rows=1)
        # the same two listings as mainboard IPOs (NSE past-issues format; SYNTHETIC issue prices)
        issues = [
            {"symbol": sym, "companyName": f"{sym} Ltd", "securityType": "Equity", "issuePrice": f"{float(fr[(sym, '1d')]['open'].iloc[0]) * 0.9:.0f}", "listingDate": fr[(sym, "1d")].index[0].strftime("%d-%b-%Y").upper()}
            for sym in IPO_SYMBOLS
        ]
        s.universe.refresh_recent_ipos(payload=issues, equity_text=eq, source="synthetic-demo", min_rows=1, equity_min_rows=1)

        class _NoSplits:  # the synthetic histories have no splits / bonus issues
            name = "synthetic"

            def splits(self, symbol):
                return {}

        s.universe.refresh_ipo_splits(_NoSplits(), pause_s=0)
        from app.groups import save_classification

        keys = ("macro", "sector", "industry", "basic_industry")
        save_classification(s.engine, {sym: (dict(zip(keys, c)), None) for sym, c in DEMO_CLASSIFICATION.items()}, source="synthetic-demo")
        # SYNTHETIC delivery % (NSE equity bhavcopy format) for the last 120 sessions
        for d, text in delivery_texts(fr).items():
            s.delivery.store_text(d, text, source="synthetic-demo")
        # SYNTHETIC corporate actions (chart markers, Data status row)
        from app import corpactions

        for year, rows in sorted(corp_action_rows(fr).items()):
            corpactions.store_year(s.engine, year, corpactions.normalize_nse(rows))
        s.indices.refresh_catalogue(catalogue(cal), min_rows=5)
        s.indices.refresh_all()
        from app.scanner import ScanRequest

        for tf in ("1w", "1d", "1h"):
            sid = s.scans.run_now(ScanRequest(universe="all", timeframe=tf, trigger="startup"), timeout=600)
            print(f"[demo] scan {tf}: {sid}", flush=True)
        print(f"[demo] ready - SYNTHETIC data in {root}", flush=True)

    threading.Thread(target=boot, daemon=True).start()
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
