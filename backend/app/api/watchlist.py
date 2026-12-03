"""Watchlist API (app/watchlist.py, docs/watchlist.md). Per user: the X-PAS-User header,
else the single local user (as for drawings)."""

from __future__ import annotations

import json
from datetime import date
from typing import Any, Literal

from fastapi import APIRouter, Body, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from .. import drawings as dr
from ..services import Services
from ..timeutil import now_ist
from ..watchlist import WatchlistError

router = APIRouter(prefix="/api/watchlist")

Status = Literal["watching", "ready", "in_trade", "closed", "dropped"]
Price = Field(default=None, gt=0, lt=1e9)


def svc(request: Request) -> Services:
    return request.app.state.services


def user_of(x_pas_user: str | None) -> str:
    try:
        return dr.norm_user(x_pas_user)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except WatchlistError as exc:
        detail: Any = {"message": exc.message, **exc.detail} if exc.detail else exc.message
        raise HTTPException(status_code=exc.status, detail=detail)


class CategoryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=60)
    color: str | None = Field(default=None, pattern=r"^#[0-9A-Fa-f]{6}$")
    description: str | None = Field(default=None, max_length=500)


class CategoryPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=60)
    color: str | None = Field(default=None, pattern=r"^#[0-9A-Fa-f]{6}$")
    description: str | None = Field(default=None, max_length=500)
    sort_order: int | None = Field(default=None, ge=0, le=10_000)


class CategoryOrder(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[int] = Field(max_length=200)


class ItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: str = Field(min_length=1, max_length=80)
    instrument: Literal["stock", "index"] = "stock"
    category_id: int | None = None
    category_name: str | None = Field(default=None, max_length=60, description="used when category_id is empty: found by name or created")
    status: Status = "watching"
    reason: str | None = Field(default=None, max_length=300)
    note: str | None = Field(default=None, max_length=4000)
    timeframe: str | None = Field(default=None, max_length=8)
    source: str | None = Field(default=None, max_length=80)
    entry_price: float | None = Price
    stop_price: float | None = Price
    target_price: float | None = Price
    review_on: date | None = None


class ItemPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)
    category_id: int | None = None
    status: Status | None = None
    reason: str | None = Field(default=None, max_length=300)
    timeframe: str | None = Field(default=None, max_length=8)
    entry_price: float | None = Price
    stop_price: float | None = Price
    target_price: float | None = Price
    review_on: date | None = None


class NoteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=4000)


@router.get("")
def watchlist(request: Request, x_pas_user: str | None = Header(None)) -> dict[str, Any]:
    return _call(svc(request).watchlist.listing, user_of(x_pas_user))


@router.get("/symbol")
def symbol_membership(
    request: Request,
    symbol: str = Query(..., min_length=1, max_length=80),
    instrument: Literal["stock", "index"] = "stock",
    x_pas_user: str | None = Header(None),
) -> dict[str, Any]:
    s = svc(request)
    owner = user_of(x_pas_user)
    with s.engine.connect() as conn:
        cats = s.watchlist._categories(conn, owner)
    return {"symbol": symbol.upper(), "items": _call(s.watchlist.membership, owner, symbol, instrument), "categories": [{k: c[k] for k in ("id", "name", "color")} for c in cats]}


@router.post("/categories", status_code=201)
def create_category(request: Request, body: CategoryIn, x_pas_user: str | None = Header(None)) -> dict[str, Any]:
    return _call(svc(request).watchlist.create_category, user_of(x_pas_user), body.name, body.color, body.description)


@router.patch("/categories/{category_id}")
def patch_category(request: Request, category_id: int, body: CategoryPatch, x_pas_user: str | None = Header(None)) -> dict[str, Any]:
    patch = {k: getattr(body, k) for k in body.model_fields_set}
    return _call(svc(request).watchlist.update_category, user_of(x_pas_user), category_id, patch)


@router.put("/categories/order")
def order_categories(request: Request, body: CategoryOrder, x_pas_user: str | None = Header(None)) -> list[dict[str, Any]]:
    return _call(svc(request).watchlist.order_categories, user_of(x_pas_user), body.ids)


@router.delete("/categories/{category_id}")
def delete_category(request: Request, category_id: int, move_to: int | None = Query(None), x_pas_user: str | None = Header(None)) -> dict[str, Any]:
    return _call(svc(request).watchlist.delete_category, user_of(x_pas_user), category_id, move_to)


@router.post("/items")
def add_item(request: Request, body: ItemIn, response: Response, x_pas_user: str | None = Header(None)) -> dict[str, Any]:
    res = _call(svc(request).watchlist.add_item, user_of(x_pas_user), body.model_dump())
    response.status_code = 201 if res["created"] else 200
    return res


@router.patch("/items/{item_id}")
def patch_item(request: Request, item_id: int, body: ItemPatch, x_pas_user: str | None = Header(None)) -> dict[str, Any]:
    patch = {k: getattr(body, k) for k in body.model_fields_set if k != "version"}
    return _call(svc(request).watchlist.update_item, user_of(x_pas_user), item_id, patch, body.version)


@router.delete("/items/{item_id}", status_code=204)
def delete_item(request: Request, item_id: int, x_pas_user: str | None = Header(None)) -> Response:
    _call(svc(request).watchlist.delete_item, user_of(x_pas_user), item_id)
    return Response(status_code=204)


@router.get("/items/{item_id}/notes")
def item_notes(request: Request, item_id: int, x_pas_user: str | None = Header(None)) -> list[dict[str, Any]]:
    return _call(svc(request).watchlist.notes, user_of(x_pas_user), item_id)


@router.post("/items/{item_id}/notes", status_code=201)
def add_note(request: Request, item_id: int, body: NoteIn, x_pas_user: str | None = Header(None)) -> dict[str, Any]:
    return _call(svc(request).watchlist.add_note, user_of(x_pas_user), item_id, body.text)


@router.patch("/notes/{note_id}")
def edit_note(request: Request, note_id: int, body: NoteIn, x_pas_user: str | None = Header(None)) -> dict[str, Any]:
    return _call(svc(request).watchlist.edit_note, user_of(x_pas_user), note_id, body.text)


@router.delete("/notes/{note_id}", status_code=204)
def delete_note(request: Request, note_id: int, x_pas_user: str | None = Header(None)) -> Response:
    _call(svc(request).watchlist.delete_note, user_of(x_pas_user), note_id)
    return Response(status_code=204)


@router.get("/export")
def export(request: Request, format: Literal["json", "csv"] = "json", user: str | None = Query(None, max_length=64), x_pas_user: str | None = Header(None)) -> Response:
    """Download (a plain link cannot send the header, so ``user`` may name the owner)."""
    s = svc(request)
    owner = user_of(x_pas_user or user)
    stamp = f"{now_ist():%Y%m%d-%H%M}"
    if format == "csv":
        body = _call(s.watchlist.export_csv, owner)
        return Response(content=body, media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="watchlist-{stamp}.csv"'})
    data = _call(s.watchlist.export_json, owner)
    return Response(
        content=json.dumps(data, indent=2, default=str),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="watchlist-{stamp}.json"'},
    )


@router.post("/import")
def import_watchlist(request: Request, payload: dict[str, Any] = Body(...), x_pas_user: str | None = Header(None)) -> dict[str, Any]:
    return _call(svc(request).watchlist.import_json, user_of(x_pas_user), payload)
