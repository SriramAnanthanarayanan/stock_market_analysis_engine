"""Watchlist: categories, items, notes journal, export / import (app/watchlist.py)."""

from __future__ import annotations

import csv
import io
from datetime import timedelta

from sqlalchemy import select, update

from app import database as db
from app.timeutil import now_ist
from tests.test_api import refresh, wait_scan

ALICE = {"X-PAS-User": "alice"}


def _scan(client):
    st = wait_scan(client, refresh(client, timeframe="1d")["scan_id"])
    assert st["state"] == "completed"


def _items(client, headers=None):
    return client.get("/api/watchlist", headers=headers or {}).json()


def test_add_creates_default_category_records_price_and_journal(client_env):
    client, s, provider, settings = client_env
    _scan(client)
    r = client.post("/api/watchlist/items", json={"symbol": "rwalk", "reason": "VCP 3T near pivot", "note": "watch the pivot", "source": "vcp", "timeframe": "1d"})
    assert r.status_code == 201, r.text
    res = r.json()
    assert res["created"] and res["category"]["name"] == "My watchlist" and res["item"]["symbol"] == "RWALK"
    df = s.store.load_current("RWALK", "1d")
    assert res["item"]["added_price"] == float(df["close"].iloc[-1]) and res["item"]["added_price_date"] == df.index[-1].date().isoformat()
    w = _items(client)
    assert [c["count"] for c in w["categories"]] == [1]
    it = w["items"][0]
    assert it["change_since_added"] == 0.0 and it["notes_count"] == 2 and it["last_note"]["text"] == "watch the pivot"
    assert it["company"] and it["status"] == "watching" and it["review_due"] is False
    notes = client.get(f"/api/watchlist/items/{it['id']}/notes").json()
    assert [n["kind"] for n in notes] == ["note", "added"] and "from vcp" in notes[1]["text"] and notes[1]["price"] == it["added_price"]
    # adding again returns the existing item (and keeps the new note)
    r2 = client.post("/api/watchlist/items", json={"symbol": "RWALK", "note": "still basing"})
    assert r2.status_code == 200 and not r2.json()["created"] and r2.json()["item"]["id"] == it["id"]
    assert _items(client)["items"][0]["notes_count"] == 3
    # unknown symbols are refused
    assert client.post("/api/watchlist/items", json={"symbol": "NOSUCH"}).status_code == 404
    assert client.post("/api/watchlist/items", json={"symbol": "NOSUCHIDX", "instrument": "index"}).status_code == 404


def test_categories_same_stock_in_two_lists_and_safe_delete(client_env):
    client, s, provider, settings = client_env
    _scan(client)
    vcp = client.post("/api/watchlist/categories", json={"name": "VCP"}).json()
    brk = client.post("/api/watchlist/categories", json={"name": "Breakouts", "color": "#112233"}).json()
    assert client.post("/api/watchlist/categories", json={"name": "vcp"}).status_code == 409
    assert brk["color"] == "#112233" and vcp["color"].startswith("#")
    a = client.post("/api/watchlist/items", json={"symbol": "ATRI", "category_id": vcp["id"]}).json()["item"]
    b = client.post("/api/watchlist/items", json={"symbol": "ATRI", "category_id": brk["id"]}).json()["item"]
    assert a["id"] != b["id"]
    m = client.get("/api/watchlist/symbol", params={"symbol": "atri"}).json()
    assert [x["category"] for x in m["items"]] == ["VCP", "Breakouts"] and len(m["categories"]) == 2
    # moving into a category that already holds the stock is refused
    r = client.patch(f"/api/watchlist/items/{a['id']}", json={"version": 1, "category_id": brk["id"]})
    assert r.status_code == 409
    # a non-empty category is never deleted without a target, nor into a duplicate
    assert client.delete(f"/api/watchlist/categories/{vcp['id']}").status_code == 409
    r = client.delete(f"/api/watchlist/categories/{vcp['id']}", params={"move_to": brk["id"]})
    assert r.status_code == 409 and "ATRI" in r.text
    # by category name: found or created
    c = client.post("/api/watchlist/items", json={"symbol": "RECT", "category_name": "VCP"}).json()
    assert c["category"]["id"] == vcp["id"]
    assert client.delete(f"/api/watchlist/items/{b['id']}").status_code == 204
    r = client.delete(f"/api/watchlist/categories/{vcp['id']}", params={"move_to": brk["id"]})
    assert r.status_code == 200 and r.json()["moved"] == 2
    w = _items(client)
    assert [c["name"] for c in w["categories"]] == ["Breakouts"] and {x["symbol"] for x in w["items"]} == {"ATRI", "RECT"}
    moved = next(x for x in w["items"] if x["symbol"] == "ATRI")
    assert moved["version"] == 2
    assert any("Moved: VCP → Breakouts" in n["text"] for n in client.get(f"/api/watchlist/items/{moved['id']}/notes").json())
    # order
    new = client.post("/api/watchlist/categories", json={"name": "Later"}).json()
    order = client.put("/api/watchlist/categories/order", json={"ids": [new["id"], brk["id"]]}).json()
    assert [c["name"] for c in order] == ["Later", "Breakouts"]
    assert client.put("/api/watchlist/categories/order", json={"ids": [new["id"]]}).status_code == 422
    r = client.patch(f"/api/watchlist/categories/{new['id']}", json={"name": "Later review", "color": "#AABBCC"})
    assert r.json()["name"] == "Later review"


def test_update_versions_status_levels_and_review(client_env):
    client, s, provider, settings = client_env
    _scan(client)
    it = client.post("/api/watchlist/items", json={"symbol": "FCHAN"}).json()["item"]
    last = it["added_price"]
    assert client.patch(f"/api/watchlist/items/{it['id']}", json={"version": 7, "status": "ready"}).status_code == 409
    yesterday = (now_ist().date() - timedelta(days=1)).isoformat()
    body = {"version": 1, "status": "in_trade", "entry_price": round(last, 2), "stop_price": round(last * 0.95, 2), "target_price": round(last * 1.15, 2), "review_on": yesterday}
    r = client.patch(f"/api/watchlist/items/{it['id']}", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["version"] == 2 and r.json()["status"] == "in_trade"
    row = _items(client)["items"][0]
    assert abs(row["risk_reward"] - 3.0) < 0.01 and abs(row["to_stop"] + 0.05) < 0.002 and row["review_due"] is True
    kinds = [n["kind"] for n in client.get(f"/api/watchlist/items/{it['id']}/notes").json()]
    assert kinds[:2] == ["status", "levels"] or kinds[:2] == ["levels", "status"]
    # null clears a level; an omitted field is left alone
    r = client.patch(f"/api/watchlist/items/{it['id']}", json={"version": 2, "target_price": None})
    assert r.json()["target_price"] is None and r.json()["entry_price"] == body["entry_price"]
    assert _items(client)["items"][0]["risk_reward"] is None
    assert client.patch(f"/api/watchlist/items/{it['id']}", json={"version": 3, "status": "bogus"}).status_code == 422
    assert client.patch(f"/api/watchlist/items/{it['id']}", json={"version": 3, "stop_price": -1}).status_code == 422


def test_notes_edit_delete_and_users_are_separate(client_env):
    client, s, provider, settings = client_env
    _scan(client)
    it = client.post("/api/watchlist/items", json={"symbol": "RECT"}).json()["item"]
    n = client.post(f"/api/watchlist/items/{it['id']}/notes", json={"text": "tight base, volume dry-up"}).json()
    assert n["kind"] == "note" and n["price"] == it["added_price"]
    e = client.patch(f"/api/watchlist/notes/{n['id']}", json={"text": "tight base, volume dry-up (3 weeks)"})
    assert e.status_code == 200 and e.json()["updated_at"]
    auto = next(x for x in client.get(f"/api/watchlist/items/{it['id']}/notes").json() if x["kind"] == "added")
    assert client.patch(f"/api/watchlist/notes/{auto['id']}", json={"text": "x"}).status_code == 422
    # another user sees nothing and cannot touch this user's rows
    assert _items(client, ALICE)["items"] == [] and _items(client, ALICE)["categories"] == []
    assert client.get(f"/api/watchlist/items/{it['id']}/notes", headers=ALICE).status_code == 404
    assert client.delete(f"/api/watchlist/notes/{n['id']}", headers=ALICE).status_code == 404
    assert client.delete(f"/api/watchlist/items/{it['id']}", headers=ALICE).status_code == 404
    assert client.get("/api/watchlist", headers={"X-PAS-User": "bad user!"}).status_code == 422
    assert client.delete(f"/api/watchlist/notes/{n['id']}").status_code == 204
    assert client.delete(f"/api/watchlist/items/{it['id']}").status_code == 204
    with s.engine.connect() as conn:
        assert conn.execute(select(db.watchlist_notes).where(db.watchlist_notes.c.item_id == it["id"])).first() is None


def test_change_since_added_follows_the_current_series(client_env):
    """A split adjustment after adding (all earlier prices divided) must not show as a
    loss: the change compares with the same day's close in the current series."""
    client, s, provider, settings = client_env
    _scan(client)
    it = client.post("/api/watchlist/items", json={"symbol": "RWALK"}).json()["item"]
    df = s.store.load_current("RWALK", "1d")
    adj = df.copy()
    for c in ("open", "high", "low", "close"):
        adj[c] = adj[c] / 2.0
    s.store.save("RWALK", "1d", adj)
    row = _items(client)["items"][0]
    assert row["added_price"] == it["added_price"] and abs(row["last_close"] - it["added_price"] / 2.0) < 1e-9
    assert row["change_since_added"] == 0.0
    # added on another basis on a day the series no longer has: not comparable, never mixed
    with s.engine.begin() as conn:
        conn.execute(update(db.watchlist_items).where(db.watchlist_items.c.id == it["id"]).values(added_price_date="1990-01-01", added_price_basis="broker_raw"))
    row = _items(client)["items"][0]
    assert row["change_since_added"] is None and "not comparable" in row["change_note"]


def test_export_import_merges_and_never_overwrites_newer(client_env):
    client, s, provider, settings = client_env
    _scan(client)
    cat = client.post("/api/watchlist/categories", json={"name": "Swing"}).json()
    it = client.post("/api/watchlist/items", json={"symbol": "ATRI", "category_id": cat["id"], "note": "first look", "reason": "triangle"}).json()["item"]
    client.post("/api/watchlist/items", json={"symbol": "RECT"})
    exp = client.get("/api/watchlist/export").json()
    assert exp["format"] == "pas-watchlist" and len(exp["items"]) == 2 and "owner" in exp
    assert all("id" not in x and "owner" not in x for x in exp["items"])
    r = client.post("/api/watchlist/import", json=exp, headers=ALICE).json()
    # no category given: the first category (Swing) is the default
    assert r["categories_created"] == 1 and r["items_created"] == 2 and r["notes_added"] == 3
    again = client.post("/api/watchlist/import", json=exp, headers=ALICE).json()
    assert again["items_created"] == 0 and again["notes_added"] == 0 and again["items_kept_newer"] == 2
    # the local copy changes after the export: an import of the older export keeps it
    client.patch(f"/api/watchlist/items/{it['id']}", json={"version": 1, "status": "ready"})
    r = client.post("/api/watchlist/import", json=exp).json()
    assert r["items_kept_newer"] == 2 and r["items_created"] == 0
    assert next(x for x in _items(client)["items"] if x["symbol"] == "ATRI")["status"] == "ready"
    assert client.post("/api/watchlist/import", json={"format": "other"}).status_code == 422
    csv_text = client.get("/api/watchlist/export", params={"format": "csv"}).text
    rows = list(csv.DictReader(io.StringIO(csv_text)))
    assert {r["symbol"] for r in rows} == {"ATRI", "RECT"} and next(r for r in rows if r["symbol"] == "ATRI")["category"] == "Swing"
    assert next(r for r in rows if r["symbol"] == "ATRI")["last_note"] == "first look"
