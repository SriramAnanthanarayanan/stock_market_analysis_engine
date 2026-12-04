"""Corporate actions API (app/corpactions.py, docs/corporate-actions.md)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request

from ..services import Services

router = APIRouter(prefix="/api/corporate-actions")


def svc(request: Request) -> Services:
    return request.app.state.services


@router.get("")
def actions(request: Request, symbol: str = Query(..., min_length=1, max_length=40)) -> dict[str, Any]:
    """Past actions (chart markers) and announced ones with a later ex-date."""
    return svc(request).corp_actions.chart(symbol)


@router.get("/status")
def status(request: Request) -> dict[str, Any]:
    return svc(request).corp_actions.status()


@router.post("/refresh")
def refresh(request: Request, force: bool = False) -> dict[str, Any]:
    """Fetch the NSE list again (the current and previous year; ``force``: every year)."""
    return svc(request).corp_actions.start_update(force=force)
