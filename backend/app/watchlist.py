"""Watchlist: stocks and indices the user wants to follow, in user-defined categories,
with a status, optional trade levels, a review date and a notes journal.

The point is to come back to a chart later and check the idea: every journal entry
records the last daily close at the time it was written, and the list shows the move
since the stock was added (docs/watchlist.md).

* User data like drawings (hard rule 11): rows are removed only by the user's delete
  action; an import never overwrites a newer copy; migrations never drop them.
* Per user: ``owner`` = the X-PAS-User header (default ``local``), as for drawings.
* Prices are read from the active data source's cached daily candles (completed
  candles only). "Change since added" compares with the close of the day the item was
  added *in the current series*, so a later split / bonus adjustment or a data-source
  switch does not distort it (hard rule 4: the stored price is shown, never mixed).
* Nothing here detects or scores: the confluence score shown is read from the latest
  stored 1D snapshot (hard rule 10).
"""

from __future__ import annotations

import csv
import io
import logging
import re
import threading
from datetime import date
from typing import TYPE_CHECKING, Any

import pandas as pd
from sqlalchemy import delete, func, insert, select, update

from . import database as db
from .timeutil import IST, now_ist

if TYPE_CHECKING:
    from .services import Services

log = logging.getLogger(__name__)

STATUSES = {
    "watching": "Watching",
    "ready": "Ready (near entry)",
    "in_trade": "In trade",
    "closed": "Closed",
    "dropped": "Dropped",
}
INSTRUMENTS = ("stock", "index")
DEFAULT_CATEGORY = "My watchlist"
PALETTE = ["#4FA3E0", "#E3A33B", "#3FB68B", "#C678DD", "#E06C75", "#56B6C2", "#D19A66", "#98C379"]
COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
MAX_CATEGORIES = 100
MAX_ITEMS = 5000
MAX_NOTE = 4000
EXPORT_FORMAT = "pas-watchlist"


class WatchlistError(Exception):
    """A refused request: ``status`` is the HTTP status the API answers with."""

    def __init__(self, status: int, message: str, detail: dict[str, Any] | None = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.detail = detail or {}


def _fmt(p: float | None) -> str:
    return "-" if p is None else f"{p:,.2f}"


def _clean_text(text: str | None, limit: int) -> str | None:
    t = (text or "").strip()
    if not t:
        return None
    if len(t) > limit:
        raise WatchlistError(422, f"text longer than {limit} characters")
    return t


def _norm_symbol(symbol: str) -> str:
    sym = (symbol or "").strip().upper()
    if not sym or len(sym) > 80:
        raise WatchlistError(422, "symbol: 1-80 characters")
    return sym


class WatchlistService:
    def __init__(self, services: "Services"):
        self.s = services
        self._closes: dict[tuple, tuple[pd.Series, str | None]] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------ prices
    def closes(self, symbol: str, instrument: str) -> tuple[pd.Series | None, str | None]:
        """Completed daily closes (date -> close) of the active data source and their
        price basis. Cached per candle-file version."""
        s = self.s
        now = now_ist()
        cutoff = s.calendar.latest_completed_bar_end("1d", now)
        if instrument == "index":
            try:
                df = s.indices.frame(symbol, "1d", cutoff)
            except Exception:
                return None, None
            basis = "nse_index"
            key = None
        else:
            path = s.store.path(symbol, "1d")
            try:
                mtime = path.stat().st_mtime_ns
            except OSError:
                return None, None
            key = (s.store.provider_name, s.store.price_basis, symbol, mtime, cutoff.isoformat())
            with self._lock:
                hit = self._closes.get(key)
            if hit is not None:
                return hit
            df = s.store.load_current(symbol, "1d")
            basis = s.store.price_basis
            if df is not None and not df.empty:
                # completed candles only: the daily bar starts 09:15 and ends at the close
                df = df[pd.DatetimeIndex(df.index) <= pd.Timestamp(cutoff).tz_convert(IST).normalize() + pd.Timedelta(hours=9, minutes=15)]
        if df is None or df.empty:
            return None, basis
        closes = df["close"].astype(float).dropna()
        ser = pd.Series(closes.to_numpy(), index=[t.date() for t in pd.DatetimeIndex(closes.index)])
        ser = ser[~ser.index.duplicated(keep="last")]
        if key is not None:
            with self._lock:
                if len(self._closes) > 2000:
                    self._closes.clear()
                self._closes[key] = (ser, basis)
        return ser, basis

    def last_close(self, symbol: str, instrument: str) -> tuple[float | None, str | None, str | None]:
        ser, basis = self.closes(symbol, instrument)
        if ser is None or ser.empty:
            return None, None, basis
        return float(ser.iloc[-1]), ser.index[-1].isoformat(), basis

    # ------------------------------------------------------------ categories
    def _categories(self, conn, owner: str) -> list[dict[str, Any]]:
        t = db.watchlist_categories
        return [dict(r) for r in conn.execute(select(t).where(t.c.owner == owner).order_by(t.c.sort_order, t.c.id)).mappings()]

    def _category(self, conn, owner: str, category_id: int) -> dict[str, Any]:
        t = db.watchlist_categories
        row = conn.execute(select(t).where((t.c.owner == owner) & (t.c.id == category_id))).mappings().first()
        if row is None:
            raise WatchlistError(404, f"category {category_id} not found")
        return dict(row)

    def _ensure_default(self, conn, owner: str) -> dict[str, Any]:
        cats = self._categories(conn, owner)
        if cats:
            return cats[0]
        return self._create_category(conn, owner, DEFAULT_CATEGORY, None, None)

    def _create_category(self, conn, owner: str, name: str, color: str | None, description: str | None) -> dict[str, Any]:
        name = (name or "").strip()
        if not name or len(name) > 60:
            raise WatchlistError(422, "category name: 1-60 characters")
        if color is not None and not COLOR_RE.match(color):
            raise WatchlistError(422, "color: #RRGGBB")
        cats = self._categories(conn, owner)
        if any(c["name"].lower() == name.lower() for c in cats):
            raise WatchlistError(409, f"a category named {name!r} already exists")
        if len(cats) >= MAX_CATEGORIES:
            raise WatchlistError(422, f"at most {MAX_CATEGORIES} categories")
        now = db.now_ist_iso()
        row = {
            "owner": owner,
            "name": name,
            "color": color or PALETTE[len(cats) % len(PALETTE)],
            "description": _clean_text(description, 500),
            "sort_order": max((c["sort_order"] for c in cats), default=-1) + 1,
            "created_at": now,
            "updated_at": now,
        }
        new_id = conn.execute(insert(db.watchlist_categories).values(**row)).inserted_primary_key[0]
        return {"id": new_id, **row}

    def create_category(self, owner: str, name: str, color: str | None = None, description: str | None = None) -> dict[str, Any]:
        with self.s.engine.begin() as conn:
            return self._create_category(conn, owner, name, color, description)

    def update_category(self, owner: str, category_id: int, patch: dict[str, Any]) -> dict[str, Any]:
        t = db.watchlist_categories
        with self.s.engine.begin() as conn:
            cat = self._category(conn, owner, category_id)
            values: dict[str, Any] = {}
            if "name" in patch and patch["name"] is not None:
                name = patch["name"].strip()
                if not name or len(name) > 60:
                    raise WatchlistError(422, "category name: 1-60 characters")
                if any(c["name"].lower() == name.lower() and c["id"] != category_id for c in self._categories(conn, owner)):
                    raise WatchlistError(409, f"a category named {name!r} already exists")
                values["name"] = name
            if "color" in patch and patch["color"] is not None:
                if not COLOR_RE.match(patch["color"]):
                    raise WatchlistError(422, "color: #RRGGBB")
                values["color"] = patch["color"]
            if "description" in patch:
                values["description"] = _clean_text(patch["description"], 500)
            if "sort_order" in patch and patch["sort_order"] is not None:
                values["sort_order"] = int(patch["sort_order"])
            if values:
                values["updated_at"] = db.now_ist_iso()
                conn.execute(update(t).where(t.c.id == category_id).values(**values))
            return {**cat, **values}

    def order_categories(self, owner: str, ids: list[int]) -> list[dict[str, Any]]:
        t = db.watchlist_categories
        with self.s.engine.begin() as conn:
            cats = self._categories(conn, owner)
            known = [c["id"] for c in cats]
            if sorted(ids) != sorted(known):
                raise WatchlistError(422, "the order must list every category exactly once")
            for i, cid in enumerate(ids):
                conn.execute(update(t).where(t.c.id == cid).values(sort_order=i))
            return self._categories(conn, owner)

    def delete_category(self, owner: str, category_id: int, move_to: int | None = None) -> dict[str, Any]:
        """Delete a category. Its items move to ``move_to``; a category that still holds
        items is never deleted without a target (no user data is dropped implicitly)."""
        it, t = db.watchlist_items, db.watchlist_categories
        with self.s.engine.begin() as conn:
            cat = self._category(conn, owner, category_id)
            items = [dict(r) for r in conn.execute(select(it).where((it.c.owner == owner) & (it.c.category_id == category_id))).mappings()]
            moved = 0
            if items:
                if move_to is None:
                    raise WatchlistError(409, f"{len(items)} items are in {cat['name']!r}: choose a category to move them to, or delete the items first", {"items": len(items)})
                if move_to == category_id:
                    raise WatchlistError(422, "move_to must be another category")
                target = self._category(conn, owner, move_to)
                have = {(r["instrument"], r["symbol"]) for r in conn.execute(select(it.c.instrument, it.c.symbol).where((it.c.owner == owner) & (it.c.category_id == move_to))).mappings()}
                dup = sorted(r["symbol"] for r in items if (r["instrument"], r["symbol"]) in have)
                if dup:
                    raise WatchlistError(409, f"already in {target['name']!r}: {', '.join(dup[:20])} - remove them from one of the two categories first", {"duplicates": dup})
                now = db.now_ist_iso()
                for r in items:
                    conn.execute(update(it).where(it.c.id == r["id"]).values(category_id=move_to, version=r["version"] + 1, updated_at=now))
                    self._journal(conn, owner, r, "moved", f"Moved: {cat['name']} → {target['name']} (category deleted)")
                moved = len(items)
            conn.execute(delete(t).where(t.c.id == category_id))
            return {"deleted": category_id, "moved": moved, "move_to": move_to}

    # ------------------------------------------------------------ items
    def _item(self, conn, owner: str, item_id: int) -> dict[str, Any]:
        it = db.watchlist_items
        row = conn.execute(select(it).where((it.c.owner == owner) & (it.c.id == item_id))).mappings().first()
        if row is None:
            raise WatchlistError(404, f"watchlist item {item_id} not found")
        return dict(row)

    def _journal(self, conn, owner: str, item: dict[str, Any], kind: str, text: str) -> dict[str, Any]:
        price, pdate, _ = self.last_close(item["symbol"], item["instrument"])
        row = {"item_id": item["id"], "owner": owner, "kind": kind, "text": text, "price": price, "price_date": pdate, "created_at": db.now_ist_iso(), "updated_at": None}
        new_id = conn.execute(insert(db.watchlist_notes).values(**row)).inserted_primary_key[0]
        return {"id": new_id, **row}

    def _validate_symbol(self, symbol: str, instrument: str) -> dict[str, Any]:
        if instrument not in INSTRUMENTS:
            raise WatchlistError(422, "instrument: stock or index")
        if instrument == "index":
            meta = self.s.indices.registry.get(symbol)
            if meta is None:
                raise WatchlistError(404, f"index {symbol} not found")
            return {"company": meta.get("name") or symbol, "industry": None}
        meta = self.s.universe.stock(symbol)
        if meta is None:
            raise WatchlistError(404, f"stock {symbol} not found (not in the stock list)")
        return meta

    @staticmethod
    def _levels(values: dict[str, Any]) -> None:
        for k in ("entry_price", "stop_price", "target_price"):
            v = values.get(k)
            if v is not None and not (0 < float(v) < 1e9):
                raise WatchlistError(422, f"{k}: a positive price")

    def add_item(self, owner: str, body: dict[str, Any]) -> dict[str, Any]:
        """Add a stock / index to a category (default: the first category, created on first
        use). Adding what is already there returns the existing item (plus the note)."""
        sym = _norm_symbol(body.get("symbol", ""))
        instrument = body.get("instrument") or "stock"
        self._validate_symbol(sym, instrument)
        status = body.get("status") or "watching"
        if status not in STATUSES:
            raise WatchlistError(422, f"status: one of {', '.join(STATUSES)}")
        self._levels(body)
        note = _clean_text(body.get("note"), MAX_NOTE)
        reason = _clean_text(body.get("reason"), 300)
        review = body.get("review_on")
        it = db.watchlist_items
        with self.s.engine.begin() as conn:
            if body.get("category_id") is not None:
                cat = self._category(conn, owner, int(body["category_id"]))
            elif (body.get("category_name") or "").strip():
                name = body["category_name"].strip()
                cat = next((c for c in self._categories(conn, owner) if c["name"].lower() == name.lower()), None) or self._create_category(conn, owner, name, None, None)
            else:
                cat = self._ensure_default(conn, owner)
            existing = conn.execute(
                select(it).where((it.c.owner == owner) & (it.c.category_id == cat["id"]) & (it.c.instrument == instrument) & (it.c.symbol == sym))
            ).mappings().first()
            if existing is not None:
                item = dict(existing)
                if note:
                    self._journal(conn, owner, item, "note", note)
                return {"item": item, "category": cat, "created": False}
            count = conn.execute(select(func.count()).select_from(it).where(it.c.owner == owner)).scalar() or 0
            if count >= MAX_ITEMS:
                raise WatchlistError(422, f"at most {MAX_ITEMS} watchlist items")
            price, pdate, basis = self.last_close(sym, instrument)
            now = db.now_ist_iso()
            row = {
                "owner": owner,
                "category_id": cat["id"],
                "symbol": sym,
                "instrument": instrument,
                "status": status,
                "reason": reason,
                "timeframe": (body.get("timeframe") or None),
                "source": (body.get("source") or None),
                "added_at": now,
                "added_price": price,
                "added_price_date": pdate,
                "added_price_basis": basis,
                "entry_price": body.get("entry_price"),
                "stop_price": body.get("stop_price"),
                "target_price": body.get("target_price"),
                "review_on": review.isoformat() if isinstance(review, date) else (review or None),
                "version": 1,
                "updated_at": now,
            }
            new_id = conn.execute(insert(it).values(**row)).inserted_primary_key[0]
            item = {"id": new_id, **row}
            where = f" from {row['source']}" if row["source"] else ""
            at = f" at {_fmt(price)} (close {pdate})" if price is not None else " (no cached price yet)"
            self._journal(conn, owner, item, "added", f"Added to {cat['name']}{where}{at}" + (f" - {reason}" if reason else ""))
            if note:
                self._journal(conn, owner, item, "note", note)
            return {"item": item, "category": cat, "created": True}

    def update_item(self, owner: str, item_id: int, patch: dict[str, Any], version: int) -> dict[str, Any]:
        """Change category / status / reason / levels / review date. ``version`` must
        match (another window may have changed the item): 409 otherwise."""
        it = db.watchlist_items
        with self.s.engine.begin() as conn:
            item = self._item(conn, owner, item_id)
            if item["version"] != version:
                raise WatchlistError(409, f"the item was changed in another window (server version {item['version']})", {"current": item})
            values: dict[str, Any] = {}
            notes: list[tuple[str, str]] = []
            if patch.get("category_id") is not None and int(patch["category_id"]) != item["category_id"]:
                src = self._category(conn, owner, item["category_id"])
                dst = self._category(conn, owner, int(patch["category_id"]))
                clash = conn.execute(
                    select(it.c.id).where((it.c.owner == owner) & (it.c.category_id == dst["id"]) & (it.c.instrument == item["instrument"]) & (it.c.symbol == item["symbol"]))
                ).first()
                if clash is not None:
                    raise WatchlistError(409, f"{item['symbol']} is already in {dst['name']!r}")
                values["category_id"] = dst["id"]
                notes.append(("moved", f"Moved: {src['name']} → {dst['name']}"))
            if patch.get("status") is not None and patch["status"] != item["status"]:
                if patch["status"] not in STATUSES:
                    raise WatchlistError(422, f"status: one of {', '.join(STATUSES)}")
                values["status"] = patch["status"]
                notes.append(("status", f"Status: {STATUSES[item['status']]} → {STATUSES[patch['status']]}"))
            if "reason" in patch:
                values["reason"] = _clean_text(patch["reason"], 300)
            if "timeframe" in patch:
                values["timeframe"] = patch["timeframe"] or None
            if "review_on" in patch:
                r = patch["review_on"]
                values["review_on"] = r.isoformat() if isinstance(r, date) else (r or None)
            lv = {k: patch[k] for k in ("entry_price", "stop_price", "target_price") if k in patch}
            if lv:
                self._levels(lv)
                changed = {k: v for k, v in lv.items() if v != item[k]}
                if changed:
                    values.update(changed)
                    merged = {**item, **changed}
                    notes.append(("levels", f"Levels: entry {_fmt(merged['entry_price'])} · stop {_fmt(merged['stop_price'])} · target {_fmt(merged['target_price'])}"))
            if not values:
                return item
            values["version"] = item["version"] + 1
            values["updated_at"] = db.now_ist_iso()
            res = conn.execute(update(it).where((it.c.id == item_id) & (it.c.version == version)).values(**values))
            if res.rowcount != 1:  # pragma: no cover - concurrent writer between read and update
                raise WatchlistError(409, "the item was changed in another window")
            item = {**item, **values}
            for kind, text in notes:
                self._journal(conn, owner, item, kind, text)
            return item

    def delete_item(self, owner: str, item_id: int) -> None:
        """The user's delete action: the item and its journal."""
        with self.s.engine.begin() as conn:
            self._item(conn, owner, item_id)
            conn.execute(delete(db.watchlist_notes).where((db.watchlist_notes.c.item_id == item_id) & (db.watchlist_notes.c.owner == owner)))
            conn.execute(delete(db.watchlist_items).where(db.watchlist_items.c.id == item_id))

    # ------------------------------------------------------------ notes
    def notes(self, owner: str, item_id: int) -> list[dict[str, Any]]:
        n = db.watchlist_notes
        with self.s.engine.connect() as conn:
            self._item(conn, owner, item_id)
            return [dict(r) for r in conn.execute(select(n).where((n.c.item_id == item_id) & (n.c.owner == owner)).order_by(n.c.created_at.desc(), n.c.id.desc())).mappings()]

    def add_note(self, owner: str, item_id: int, text: str) -> dict[str, Any]:
        t = _clean_text(text, MAX_NOTE)
        if not t:
            raise WatchlistError(422, "the note is empty")
        with self.s.engine.begin() as conn:
            item = self._item(conn, owner, item_id)
            return self._journal(conn, owner, item, "note", t)

    def edit_note(self, owner: str, note_id: int, text: str) -> dict[str, Any]:
        n = db.watchlist_notes
        t = _clean_text(text, MAX_NOTE)
        if not t:
            raise WatchlistError(422, "the note is empty")
        with self.s.engine.begin() as conn:
            row = conn.execute(select(n).where((n.c.id == note_id) & (n.c.owner == owner))).mappings().first()
            if row is None:
                raise WatchlistError(404, f"note {note_id} not found")
            if row["kind"] != "note":
                raise WatchlistError(422, "automatic journal entries (added / status / moved / levels) cannot be edited")
            now = db.now_ist_iso()
            conn.execute(update(n).where(n.c.id == note_id).values(text=t, updated_at=now))
            return {**dict(row), "text": t, "updated_at": now}

    def delete_note(self, owner: str, note_id: int) -> None:
        n = db.watchlist_notes
        with self.s.engine.begin() as conn:
            row = conn.execute(select(n.c.id).where((n.c.id == note_id) & (n.c.owner == owner))).first()
            if row is None:
                raise WatchlistError(404, f"note {note_id} not found")
            conn.execute(delete(n).where(n.c.id == note_id))

    # ------------------------------------------------------------ reads
    def _confluence(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        if not symbols:
            return {}
        r, cs = db.confluence_runs, db.confluence_snapshots
        with self.s.engine.connect() as conn:
            run = conn.execute(select(r.c.snapshot_id, r.c.created_at).where(r.c.timeframe == "1d").order_by(r.c.created_at.desc())).first()
            if run is None:
                return {}
            rows = conn.execute(
                select(cs.c.symbol, cs.c.score, cs.c.band).where((cs.c.snapshot_id == run.snapshot_id) & (cs.c.direction == "bullish") & cs.c.symbol.in_(symbols))
            ).mappings()
            return {x["symbol"]: {"score": x["score"], "band": x["band"], "snapshot_at": run.created_at} for x in rows}

    def enrich(self, item: dict[str, Any], meta: dict[str, Any] | None, today: date) -> dict[str, Any]:
        ser, basis = self.closes(item["symbol"], item["instrument"])
        last = float(ser.iloc[-1]) if ser is not None and not ser.empty else None
        last_date = ser.index[-1].isoformat() if ser is not None and not ser.empty else None
        ref = None
        ref_note = None
        if ser is not None and item.get("added_price_date"):
            try:
                d = date.fromisoformat(item["added_price_date"])
            except ValueError:
                d = None
            if d is not None and d in ser.index:
                ref = float(ser.loc[d])
        if ref is None and item.get("added_price") and item.get("added_price_basis") == basis:
            ref = float(item["added_price"])
        if ref is None and item.get("added_price"):
            ref_note = "added on another price basis (data source switched): change not comparable"
        chg = (last / ref - 1.0) if (last is not None and ref) else None

        def dist(level: float | None) -> float | None:
            return (level / last - 1.0) if (level and last) else None

        e, sl, tg = item.get("entry_price"), item.get("stop_price"), item.get("target_price")
        rr = None
        if e and sl and tg and (tg - e) * (e - sl) > 0:
            rr = abs(tg - e) / abs(e - sl)
        review = item.get("review_on")
        return {
            **{k: v for k, v in item.items() if k != "owner"},
            "company": (meta or {}).get("company"),
            "industry": (meta or {}).get("industry"),
            "status_label": STATUSES.get(item["status"], item["status"]),
            "last_close": last,
            "last_date": last_date,
            "price_basis": basis,
            "ref_close": ref,
            "change_since_added": chg,
            "change_note": ref_note,
            "to_entry": dist(e),
            "to_stop": dist(sl),
            "to_target": dist(tg),
            "risk_reward": rr,
            "review_due": bool(review and review <= today.isoformat()),
        }

    def listing(self, owner: str) -> dict[str, Any]:
        it, n = db.watchlist_items, db.watchlist_notes
        with self.s.engine.connect() as conn:
            cats = self._categories(conn, owner)
            items = [dict(r) for r in conn.execute(select(it).where(it.c.owner == owner).order_by(it.c.added_at.desc(), it.c.id.desc())).mappings()]
            counts = {r.item_id: r.n for r in conn.execute(select(n.c.item_id, func.count().label("n")).where(n.c.owner == owner).group_by(n.c.item_id))}
            last_notes: dict[int, dict[str, Any]] = {}
            for r in conn.execute(select(n).where((n.c.owner == owner) & (n.c.kind == "note")).order_by(n.c.created_at, n.c.id)).mappings():
                last_notes[r["item_id"]] = {"text": r["text"], "created_at": r["created_at"]}
            stocks = {r["symbol"]: dict(r) for r in conn.execute(select(db.stocks.c.symbol, db.stocks.c.company, db.stocks.c.industry).where(db.stocks.c.symbol.in_([x["symbol"] for x in items if x["instrument"] == "stock"]))).mappings()}
        idx_names = {}
        for x in items:
            if x["instrument"] == "index":
                m = self.s.indices.registry.get(x["symbol"])
                idx_names[x["symbol"]] = {"company": (m or {}).get("name"), "industry": None}
        conf = self._confluence(sorted({x["symbol"] for x in items if x["instrument"] == "stock"}))
        today = now_ist().date()
        out_items = []
        for x in items:
            meta = stocks.get(x["symbol"]) if x["instrument"] == "stock" else idx_names.get(x["symbol"])
            row = self.enrich(x, meta, today)
            row["notes_count"] = counts.get(x["id"], 0)
            row["last_note"] = last_notes.get(x["id"])
            row["confluence"] = conf.get(x["symbol"]) if x["instrument"] == "stock" else None
            out_items.append(row)
        per_cat: dict[int, int] = {}
        for x in items:
            per_cat[x["category_id"]] = per_cat.get(x["category_id"], 0) + 1
        return {
            "owner": owner,
            "statuses": STATUSES,
            "categories": [{**{k: v for k, v in c.items() if k != "owner"}, "count": per_cat.get(c["id"], 0)} for c in cats],
            "items": out_items,
            "time": now_ist().isoformat(timespec="seconds"),
        }

    def membership(self, owner: str, symbol: str, instrument: str = "stock") -> list[dict[str, Any]]:
        it, c = db.watchlist_items, db.watchlist_categories
        sym = _norm_symbol(symbol)
        with self.s.engine.connect() as conn:
            rows = conn.execute(
                select(it.c.id, it.c.category_id, it.c.status, it.c.version, it.c.reason, it.c.review_on, c.c.name, c.c.color)
                .select_from(it.join(c, c.c.id == it.c.category_id))
                .where((it.c.owner == owner) & (it.c.symbol == sym) & (it.c.instrument == instrument))
                .order_by(c.c.sort_order, c.c.id)
            ).mappings()
            return [{"item_id": r["id"], "category_id": r["category_id"], "category": r["name"], "color": r["color"], "status": r["status"], "version": r["version"], "reason": r["reason"], "review_on": r["review_on"]} for r in rows]

    # ------------------------------------------------------------ export / import
    def export_json(self, owner: str) -> dict[str, Any]:
        it, n = db.watchlist_items, db.watchlist_notes
        with self.s.engine.connect() as conn:
            cats = self._categories(conn, owner)
            names = {c["id"]: c["name"] for c in cats}
            items = [dict(r) for r in conn.execute(select(it).where(it.c.owner == owner).order_by(it.c.id)).mappings()]
            notes: dict[int, list[dict[str, Any]]] = {}
            for r in conn.execute(select(n).where(n.c.owner == owner).order_by(n.c.created_at, n.c.id)).mappings():
                notes.setdefault(r["item_id"], []).append({k: r[k] for k in ("kind", "text", "price", "price_date", "created_at", "updated_at")})
        drop = {"id", "owner", "category_id", "version"}
        return {
            "format": EXPORT_FORMAT,
            "version": 1,
            "owner": owner,
            "exported_at": db.now_ist_iso(),
            "categories": [{k: c[k] for k in ("name", "color", "description", "sort_order", "created_at", "updated_at")} for c in cats],
            "items": [{**{k: v for k, v in x.items() if k not in drop}, "category": names.get(x["category_id"]), "notes": notes.get(x["id"], [])} for x in items],
        }

    def export_csv(self, owner: str) -> str:
        data = self.listing(owner)
        names = {c["id"]: c["name"] for c in data["categories"]}
        cols = [
            "category", "symbol", "instrument", "company", "industry", "status", "reason", "added_at", "added_price", "added_price_date",
            "last_close", "last_date", "change_since_added_pct", "entry_price", "stop_price", "target_price", "risk_reward", "review_on",
            "confluence_score", "notes_count", "last_note",
        ]  # fmt: skip
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for x in data["items"]:
            w.writerow(
                {
                    **x,
                    "category": names.get(x["category_id"]),
                    "change_since_added_pct": None if x["change_since_added"] is None else round(100 * x["change_since_added"], 2),
                    "risk_reward": None if x["risk_reward"] is None else round(x["risk_reward"], 2),
                    "confluence_score": (x.get("confluence") or {}).get("score"),
                    "last_note": (x.get("last_note") or {}).get("text"),
                }
            )
        return buf.getvalue()

    def import_json(self, owner: str, payload: dict[str, Any]) -> dict[str, int]:
        """Merge an export into this user's watchlist. Categories match by name, items by
        (category, instrument, symbol), notes by (time, kind, text). Never overwrites a
        newer copy and never deletes anything."""
        if payload.get("format") != EXPORT_FORMAT:
            raise WatchlistError(422, f"not a watchlist export (format {payload.get('format')!r})")
        it, n, ct = db.watchlist_items, db.watchlist_notes, db.watchlist_categories
        stats = {"categories_created": 0, "items_created": 0, "items_updated": 0, "items_kept_newer": 0, "notes_added": 0, "skipped": 0}
        fields = ("status", "reason", "timeframe", "source", "entry_price", "stop_price", "target_price", "review_on")
        with self.s.engine.begin() as conn:
            cats = {c["name"].lower(): c for c in self._categories(conn, owner)}
            for c in payload.get("categories") or []:
                name = str(c.get("name") or "").strip()
                if name and name.lower() not in cats:
                    color = c.get("color") if isinstance(c.get("color"), str) and COLOR_RE.match(c["color"]) else None
                    cats[name.lower()] = self._create_category(conn, owner, name, color, c.get("description"))
                    stats["categories_created"] += 1
            for x in payload.get("items") or []:
                try:
                    sym = _norm_symbol(str(x.get("symbol") or ""))
                    instrument = x.get("instrument") or "stock"
                    if instrument not in INSTRUMENTS or x.get("status", "watching") not in STATUSES:
                        raise WatchlistError(422, "bad item")
                    cname = str(x.get("category") or DEFAULT_CATEGORY).strip()
                    cat = cats.get(cname.lower())
                    if cat is None:
                        cat = cats[cname.lower()] = self._create_category(conn, owner, cname, None, None)
                        stats["categories_created"] += 1
                    self._levels(x)
                except (WatchlistError, TypeError, ValueError):
                    stats["skipped"] += 1
                    continue
                cur = conn.execute(select(it).where((it.c.owner == owner) & (it.c.category_id == cat["id"]) & (it.c.instrument == instrument) & (it.c.symbol == sym))).mappings().first()
                if cur is None:
                    row = {
                        "owner": owner,
                        "category_id": cat["id"],
                        "symbol": sym,
                        "instrument": instrument,
                        "status": x.get("status") or "watching",
                        "added_at": x.get("added_at") or db.now_ist_iso(),
                        "added_price": x.get("added_price"),
                        "added_price_date": x.get("added_price_date"),
                        "added_price_basis": x.get("added_price_basis"),
                        "version": 1,
                        "updated_at": x.get("updated_at") or db.now_ist_iso(),
                        **{k: x.get(k) for k in fields if k != "status"},
                    }
                    item_id = conn.execute(insert(it).values(**row)).inserted_primary_key[0]
                    stats["items_created"] += 1
                else:
                    item_id = cur["id"]
                    if (x.get("updated_at") or "") > (cur["updated_at"] or ""):
                        conn.execute(update(it).where(it.c.id == item_id).values(**{k: x.get(k) for k in fields if k in x}, version=cur["version"] + 1, updated_at=x["updated_at"]))
                        stats["items_updated"] += 1
                    else:
                        stats["items_kept_newer"] += 1
                have = {(r["created_at"], r["kind"], r["text"]) for r in conn.execute(select(n.c.created_at, n.c.kind, n.c.text).where(n.c.item_id == item_id)).mappings()}
                for note in x.get("notes") or []:
                    text = str(note.get("text") or "").strip()[:MAX_NOTE]
                    key = (note.get("created_at"), note.get("kind") or "note", text)
                    if not text or not note.get("created_at") or key in have:
                        continue
                    conn.execute(
                        insert(n).values(
                            item_id=item_id,
                            owner=owner,
                            kind=key[1],
                            text=text,
                            price=note.get("price"),
                            price_date=note.get("price_date"),
                            created_at=key[0],
                            updated_at=note.get("updated_at"),
                        )
                    )
                    have.add(key)
                    stats["notes_added"] += 1
        return stats


__all__ = ["WatchlistService", "WatchlistError", "STATUSES", "DEFAULT_CATEGORY", "EXPORT_FORMAT"]
