"""Corporate actions for chart markers (docs/corporate-actions.md).

Splits, bonus issues and dividends explain sudden gaps in a chart: the cached OHLC is
split / bonus adjusted (Yahoo ``auto_adjust=False``) but dividends and demergers are not,
and an unadjusted split shows as a crash. This module stores the actions and serves them
to the charts and to the split check of the data health page.

Sources:

* **NSE corporate actions** (``/api/corporates-corporateActions?index=equities``), one
  request per calendar year for every listed company. NSE's ``subject`` text is parsed
  into actions (``parse_subject``): dividends (amount per share), bonus ``a:b`` (a new
  shares for b held -> factor (a + b) / b), face-value splits (from Rs X to Rs Y ->
  factor X / Y), consolidations (factor < 1), rights, demergers, buybacks. Other subjects
  (AGM, interest payments, redemptions) are ignored. The original text is kept.
* **Yahoo** split and dividend history (per symbol, on demand) only while no NSE year
  could be fetched (NSE blocked / offline). Yahoo reports bonus issues as splits and its
  dividend amounts are adjusted for later splits.

Display only: no detector, scan, evidence row or confluence score reads it.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any, Callable

import requests
from sqlalchemy import delete, func, insert, select

from . import database as db
from .data.universe import BROWSER_HEADERS
from .timeutil import now_ist, parse_iso

if TYPE_CHECKING:  # pragma: no cover
    from .services import Services

log = logging.getLogger(__name__)

HOME_URL = "https://www.nseindia.com/"
CA_URL = "https://www.nseindia.com/api/corporates-corporateActions?index=equities&from_date={start}&to_date={end}"
SPLIT_KINDS = ("split", "bonus", "consolidation")  # change the share base (a price factor)
KINDS = ("split", "bonus", "consolidation", "demerger", "rights", "buyback", "dividend")
FIRST_YEAR = 2000  # NSE's list goes back to the early 2000s; older years stop after 2 empty answers
YAHOO_MAX_AGE_DAYS = 30


class CorpActionError(RuntimeError):
    """NSE did not answer with a corporate-actions list (blocked, offline, HTML page)."""


# ---------------------------------------------------------------- parsing
_NUM = r"(\d+(?:\.\d+)?)"
_RS = r"(?:rs\.?|re\.?|inr|₹)\s*"


def _fmt(x: float) -> str:
    return f"{x:g}"


def parse_subject(subject: str | None) -> list[dict[str, Any]]:
    """NSE subject -> actions [{kind, label, amount, factor, ratio}]."""
    if not subject:
        return []
    text = " ".join(str(subject).replace("/-", " ").split())
    low = text.lower()
    out: list[dict[str, Any]] = []
    m = re.search(r"bonus\D{0,12}?(\d+)\s*:\s*(\d+)", low)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        if a > 0 and b > 0:
            out.append({"kind": "bonus", "label": f"Bonus {a}:{b}", "factor": (a + b) / b, "ratio": f"{a}:{b}", "amount": None})
    elif "bonus" in low:
        out.append({"kind": "bonus", "label": "Bonus", "factor": None, "ratio": None, "amount": None})
    if "consolidation" in low or "split" in low or "sub-division" in low or "sub division" in low or "subdivision" in low:
        kind = "consolidation" if "consolidation" in low else "split"
        m = re.search(rf"from\s*{_RS}{_NUM}.*?to\s*{_RS}{_NUM}", low)
        if m:
            fv_from, fv_to = float(m.group(1)), float(m.group(2))
            factor = fv_from / fv_to if fv_to > 0 else None
            if factor and factor < 1:
                kind = "consolidation"
            out.append({"kind": kind, "label": f"{'Split' if kind == 'split' else 'Consolidation'} FV {_fmt(fv_from)}→{_fmt(fv_to)}", "factor": factor, "ratio": f"{_fmt(fv_from)}:{_fmt(fv_to)}", "amount": None})
        else:
            out.append({"kind": kind, "label": "Split" if kind == "split" else "Consolidation", "factor": None, "ratio": None, "amount": None})
    if "demerger" in low or "de-merger" in low:
        out.append({"kind": "demerger", "label": "Demerger", "factor": None, "ratio": None, "amount": None})
    elif "scheme of arrangement" in low:
        out.append({"kind": "demerger", "label": "Scheme of arrangement", "factor": None, "ratio": None, "amount": None})
    if re.search(r"\brights?\b", low):
        m = re.search(r"rights?\D{0,12}?(\d+)\s*:\s*(\d+)", low)
        out.append({"kind": "rights", "label": f"Rights {m.group(1)}:{m.group(2)}" if m else "Rights", "factor": None, "ratio": f"{m.group(1)}:{m.group(2)}" if m else None, "amount": None})
    if "buy back" in low or "buyback" in low or "buy-back" in low:
        out.append({"kind": "buyback", "label": "Buyback", "factor": None, "ratio": None, "amount": None})
    if re.search(r"\bdiv(idend|\.|\b)", low):
        # one amount per dividend clause ("Interim Dividend - Rs 5 Per Share And Special Dividend - Rs 10 Per Share")
        amounts = []
        for part in re.split(r"\band\b|\+|;", low):
            if re.search(r"\bdiv", part):
                mm = re.search(rf"{_RS}{_NUM}", part)
                if mm:
                    amounts.append(float(mm.group(1)))
        if amounts:
            total = round(sum(amounts), 4)
            out.append({"kind": "dividend", "label": f"Div ₹{_fmt(total)}", "amount": total, "factor": None, "ratio": None})
        else:
            m = re.search(rf"{_NUM}\s*%", low)
            out.append({"kind": "dividend", "label": f"Div {m.group(1)}%" if m else "Dividend", "amount": None, "factor": None, "ratio": None})
    return out


def _parse_date(v: Any) -> date | None:
    if not v or str(v).strip() in ("-", ""):
        return None
    s = str(v).strip()
    for fmt in ("%d-%b-%Y", "%d-%m-%Y", "%Y-%m-%d", "%d %b %Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _get(row: dict[str, Any], *names: str) -> Any:
    low = {str(k).lower(): v for k, v in row.items()}
    for n in names:
        if n.lower() in low:
            return low[n.lower()]
    return None


def normalize_nse(rows: Any) -> list[dict[str, Any]]:
    """NSE answer -> action rows (symbol, ex_date, kind, label, subject, amount, factor,
    ratio, record_date). Rows without a symbol or ex-date are skipped."""
    if isinstance(rows, dict):
        rows = rows.get("data") or rows.get("rows") or []
    out: list[dict[str, Any]] = []
    seen: set[tuple] = set()
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        sym = str(_get(r, "symbol") or "").strip().upper()
        series = str(_get(r, "series") or "").strip().upper()
        ex = _parse_date(_get(r, "exDate", "ex_date", "EX-DATE"))
        if not sym or ex is None or (series and series not in ("EQ", "BE", "BZ")):
            continue
        subject = str(_get(r, "subject", "purpose") or "").strip()
        rec = _parse_date(_get(r, "recDate", "record_date", "RECORD DATE"))
        for a in parse_subject(subject):
            key = (sym, ex, a["kind"], a["label"])
            if key in seen:
                continue
            seen.add(key)
            out.append({"symbol": sym, "ex_date": ex.isoformat(), "subject": subject, "record_date": rec.isoformat() if rec else None, **a})
    return out


# ---------------------------------------------------------------- NSE fetch
class NseCorpActionFetcher:
    """One warmed NSE session; ``fetch(start, end)`` -> the raw list (raises CorpActionError)."""

    def __init__(self, session_factory: Callable[[], Any] = requests.Session, timeout: float = 45.0):
        self.session_factory = session_factory
        self.timeout = timeout
        self._session: Any = None

    def _sess(self) -> Any:
        if self._session is None:
            self._session = self.session_factory()
            self._session.headers.update({**BROWSER_HEADERS, "Accept": "application/json,text/html,*/*"})
            self._warm()
        return self._session

    def _warm(self) -> None:
        try:
            self._session.get(HOME_URL, timeout=self.timeout)
        except Exception:  # the list request reports the real problem
            pass

    def fetch(self, start: date, end: date) -> Any:
        url = CA_URL.format(start=start.strftime("%d-%m-%Y"), end=end.strftime("%d-%m-%Y"))
        sess = self._sess()
        for attempt in range(2):
            try:
                resp = sess.get(url, timeout=self.timeout)
            except Exception as exc:
                raise CorpActionError(f"{type(exc).__name__}: {exc}"[:300]) from exc
            if resp.status_code in (401, 403) and attempt == 0:
                self._warm()  # cookies expired
                continue
            if resp.status_code != 200:
                raise CorpActionError(f"HTTP {resp.status_code}")
            try:
                return resp.json()
            except ValueError as exc:
                raise CorpActionError("answer is not JSON (NSE served a page instead of the list)") from exc
        raise CorpActionError("HTTP 401/403 after a fresh NSE session")

    def close(self) -> None:
        if self._session is not None:
            try:
                self._session.close()
            except Exception:
                pass
            self._session = None


# ---------------------------------------------------------------- storage
def _record_fetch(conn, key: str, status: str, rows: int = 0, error: str | None = None) -> None:
    t = db.corporate_action_fetches
    values = {"status": status, "rows": rows, "fetched_at": db.now_ist_iso(), "error": error}
    if conn.execute(select(t.c.key).where(t.c.key == key)).first():
        conn.execute(t.update().where(t.c.key == key).values(**values))
    else:
        conn.execute(t.insert().values(key=key, **values))


def fetches(engine) -> dict[str, dict[str, Any]]:
    t = db.corporate_action_fetches
    with engine.connect() as conn:
        return {r["key"]: dict(r) for r in conn.execute(select(t)).mappings()}


def store_year(engine, year: int, rows: list[dict[str, Any]]) -> int:
    """Replace the NSE rows of one calendar year (a re-fetch drops withdrawn actions)."""
    t = db.corporate_actions
    now = db.now_ist_iso()
    with engine.begin() as conn:
        conn.execute(delete(t).where(t.c.source == "nse", t.c.ex_date >= f"{year}-01-01", t.c.ex_date <= f"{year}-12-31"))
        payload = [{**{k: r.get(k) for k in ("symbol", "ex_date", "kind", "label", "subject", "amount", "factor", "ratio", "record_date")}, "source": "nse", "fetched_at": now} for r in rows]
        for i in range(0, len(payload), 2000):
            conn.execute(insert(t), payload[i : i + 2000])
        _record_fetch(conn, f"nse:{year}", "ok" if payload else "empty", len(payload))
    return len(payload)


def store_yahoo(engine, symbol: str, splits: dict[date, float] | None, dividends: dict[date, float] | None) -> int:
    t = db.corporate_actions
    now = db.now_ist_iso()
    rows = []
    for d, r in sorted((splits or {}).items()):
        if r and r > 0:
            kind = "split" if r >= 1 else "consolidation"
            rows.append({"symbol": symbol, "ex_date": d.isoformat(), "kind": kind, "label": f"Split {_fmt(r)}:1 (Yahoo)" if r >= 1 else f"Consolidation 1:{_fmt(1 / r)} (Yahoo)", "subject": f"Yahoo split ratio {_fmt(r)} (bonus issues are reported as splits)", "amount": None, "factor": r, "ratio": f"{_fmt(r)}:1", "record_date": None})
    for d, a in sorted((dividends or {}).items()):
        rows.append({"symbol": symbol, "ex_date": d.isoformat(), "kind": "dividend", "label": f"Div ₹{_fmt(round(a, 2))}", "subject": f"Yahoo dividend {a:g} per share (adjusted for later splits)", "amount": a, "factor": None, "ratio": None, "record_date": None})
    with engine.begin() as conn:
        conn.execute(delete(t).where(t.c.source == "yahoo", t.c.symbol == symbol))
        if rows:
            conn.execute(insert(t), [{**r, "source": "yahoo", "fetched_at": now} for r in rows])
        _record_fetch(conn, f"yahoo:{symbol}", "ok" if splits is not None or dividends is not None else "error", len(rows), None if splits is not None or dividends is not None else "Yahoo history unavailable")
    return len(rows)


def load(engine, symbol: str) -> list[dict[str, Any]]:
    t = db.corporate_actions
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(t).where(t.c.symbol == symbol).order_by(t.c.ex_date, t.c.id)).mappings()]


def merge(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """NSE rows always; a Yahoo row only when NSE has no action of the same class
    (split-like / dividend) within 3 days of it."""
    nse = [r for r in rows if r["source"] == "nse"]

    def cls(k: str) -> str:
        return "split" if k in SPLIT_KINDS else k

    out = list(nse)
    for r in rows:
        if r["source"] == "nse":
            continue
        d = date.fromisoformat(r["ex_date"])
        if any(cls(n["kind"]) == cls(r["kind"]) and abs((date.fromisoformat(n["ex_date"]) - d).days) <= 3 for n in nse):
            continue
        out.append(r)
    return sorted(out, key=lambda r: (r["ex_date"], KINDS.index(r["kind"]) if r["kind"] in KINDS else 99))


# ---------------------------------------------------------------- service
class CorporateActionsService:
    def __init__(self, services: "Services", fetcher: NseCorpActionFetcher | None = None, first_year: int = FIRST_YEAR, spacing_s: float = 1.0):
        self.s = services
        self.engine = services.engine
        self.fetcher = fetcher or NseCorpActionFetcher()
        self.first_year = first_year
        self.spacing_s = spacing_s
        self.job: dict[str, Any] = {"state": "idle"}
        self._lock = threading.Lock()
        self._yahoo_lock = threading.Lock()

    # ---- NSE update
    def start_update(self, background: bool = True, force: bool = False, trigger: str = "manual") -> dict[str, Any]:
        with self._lock:
            if self.job.get("state") == "running":
                return dict(self.job)
            self.job = {"state": "running", "trigger": trigger, "started_at": db.now_ist_iso(), "done": 0, "stored": 0, "errors": []}
            job = self.job

        def run() -> None:
            try:
                job.update(self._update(force, job))
                job.update(state="done", finished_at=db.now_ist_iso())
            except Exception as exc:
                log.exception("corporate actions update failed")
                job.update(state="error", error=f"{type(exc).__name__}: {exc}", finished_at=db.now_ist_iso())
            finally:
                self.fetcher.close()

        if background:
            threading.Thread(target=run, name="corp-actions", daemon=True).start()
        else:
            run()
        return dict(self.job)

    def _update(self, force: bool, job: dict[str, Any]) -> dict[str, Any]:
        if not self.s.settings.network_enabled:
            return {"skipped": "network disabled"}
        known = fetches(self.engine)
        this_year = now_ist().year
        empty_run = failures = 0
        years: list[int] = []
        for year in range(this_year, self.first_year - 1, -1):
            row = known.get(f"nse:{year}")
            # the current and the previous year are always refreshed (new announcements)
            if not force and row is not None and row["status"] in ("ok", "empty") and year < this_year - 1:
                if row["status"] == "empty":
                    empty_run += 1
                    if empty_run >= 2:
                        break
                else:
                    empty_run = 0
                continue
            job["progress"] = str(year)
            try:
                raw = self.fetcher.fetch(date(year, 1, 1), date(year, 12, 31))
            except CorpActionError as exc:
                failures += 1
                job["errors"].append(f"{year}: {exc}")
                with self.engine.begin() as conn:
                    _record_fetch(conn, f"nse:{year}", "error", error=str(exc))
                if failures >= 2:
                    raise CorpActionError(f"NSE corporate actions unavailable: {exc}") from exc
                continue
            failures = 0
            n = store_year(self.engine, year, normalize_nse(raw))
            years.append(year)
            job["done"] = len(years)
            job["stored"] += n
            if n == 0 and year < this_year - 1:
                empty_run += 1
                if empty_run >= 2:
                    break
            else:
                empty_run = 0
            time.sleep(self.spacing_s)
        job.pop("progress", None)
        return {"years": years}

    def scheduled_refresh(self) -> str:
        """Daily (with the universe refresh): the current and previous year again."""
        if self.job.get("state") == "running":
            return "busy"
        self.start_update(trigger="schedule")
        return "started"

    def nse_ok(self) -> bool:
        return any(k.startswith("nse:") and v["status"] in ("ok", "empty") for k, v in fetches(self.engine).items())

    # ---- Yahoo fallback
    def _yahoo(self, symbol: str) -> None:
        """Yahoo split / dividend history of one stock while NSE could not be fetched."""
        if not self.s.settings.network_enabled or self.nse_ok():
            return
        prov = getattr(self.s, "yahoo_provider", None)
        if prov is None or not hasattr(prov, "splits"):
            return
        row = fetches(self.engine).get(f"yahoo:{symbol}")
        fetched = parse_iso(row["fetched_at"]) if row else None
        if fetched is not None and now_ist() - fetched < timedelta(days=YAHOO_MAX_AGE_DAYS if row["status"] == "ok" else 1):
            return
        with self._yahoo_lock:
            splits = prov.splits(symbol)
            dividends = prov.dividends(symbol) if hasattr(prov, "dividends") else None
            store_yahoo(self.engine, symbol, splits, dividends)

    # ---- reads
    def actions(self, symbol: str, fetch: bool = True) -> list[dict[str, Any]]:
        symbol = symbol.strip().upper()
        if fetch:
            try:
                self._yahoo(symbol)
            except Exception as exc:  # never fails a chart
                log.info("Yahoo corporate actions of %s: %s", symbol, exc)
        return merge(load(self.engine, symbol))

    def chart(self, symbol: str) -> dict[str, Any]:
        rows = self.actions(symbol)
        today = now_ist().date().isoformat()
        keep = ("ex_date", "kind", "label", "subject", "amount", "factor", "ratio", "record_date", "source")
        past = [{k: r[k] for k in keep} for r in rows if r["ex_date"] <= today]
        upcoming = [{k: r[k] for k in keep} for r in rows if r["ex_date"] > today]
        return {"symbol": symbol.strip().upper(), "actions": past, "upcoming": upcoming, "sources": sorted({r["source"] for r in rows}), "nse_years": self.nse_years()}

    def split_actions(self, symbol: str) -> list[dict[str, Any]]:
        """Split / bonus events with their factor (data health page: unadjusted split check)."""
        return [
            {"ex_date": date.fromisoformat(r["ex_date"]), "factor": r["factor"], "label": r["label"]}
            for r in self.actions(symbol, fetch=False)
            if r["kind"] in SPLIT_KINDS and r["factor"] and r["factor"] > 1
        ]

    def nse_years(self) -> list[int]:
        return sorted(int(k[4:]) for k, v in fetches(self.engine).items() if k.startswith("nse:") and v["status"] in ("ok", "empty"))

    def status(self) -> dict[str, Any]:
        t = db.corporate_actions
        with self.engine.connect() as conn:
            counts = {r[0]: r[1] for r in conn.execute(select(t.c.source, func.count()).group_by(t.c.source)).all()}
        f = fetches(self.engine)
        years = self.nse_years()
        last = max((v["fetched_at"] for k, v in f.items() if k.startswith("nse:") and v["status"] in ("ok", "empty")), default=None)
        errors = [{"key": k, "error": v["error"], "at": v["fetched_at"]} for k, v in sorted(f.items()) if v["status"] == "error"][-5:]
        return {"nse_actions": counts.get("nse", 0), "yahoo_actions": counts.get("yahoo", 0), "nse_years": [years[0], years[-1]] if years else None, "last_fetch": last, "errors": errors, "job": dict(self.job), "network_enabled": self.s.settings.network_enabled}

    def dataset_row(self) -> dict[str, Any]:
        st = self.status()
        running = st["job"].get("state") == "running"
        if st["nse_years"]:
            detail = f"{st['nse_actions']} NSE actions, {st['nse_years'][0]}-{st['nse_years'][1]}"
            state = "ok"
        elif st["yahoo_actions"]:
            detail = f"NSE list not fetched; {st['yahoo_actions']} Yahoo split / dividend events of the charts opened"
            state = "stale"
        else:
            detail = "not downloaded"
            state = "missing"
        if st["errors"]:
            detail += f"; last error: {st['errors'][-1]['error']}"
        return {"key": "corp_actions", "name": "Corporate actions (NSE)", "status": "running" if running else state, "detail": detail, "updated": st["last_fetch"], "job": st["job"]}
