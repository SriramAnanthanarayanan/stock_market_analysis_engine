"""Delivery % API (app/delivery.py, docs/delivery.md)."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Query, Request

from ..services import Services

router = APIRouter(prefix="/api/delivery")


def svc(request: Request) -> Services:
    return request.app.state.services


@router.get("/status")
def status(request: Request) -> dict[str, Any]:
    return svc(request).delivery.status()


@router.post("/refresh")
def refresh(request: Request, sessions: int | None = Query(None, ge=1, le=2500)) -> dict[str, Any]:
    """Store the missing sessions (files in the cache first; downloads only with network on)."""
    s = svc(request)
    return {**s.delivery.start_update(sessions_n=sessions), "network_enabled": s.settings.network_enabled}


@router.get("/series")
def series(
    request: Request,
    symbol: str = Query(..., min_length=1, max_length=40),
    timeframe: Literal["1d", "1w"] = "1d",
    avg_sessions: int = Query(20, ge=2, le=250),
) -> dict[str, Any]:
    return svc(request).delivery.series(symbol.strip().upper(), timeframe, avg_sessions)


@router.get("/screen")
def screen(request: Request, universe: Literal["all", "nifty500", "fno", "non_fno", "ipo"] = "all", avg_sessions: int = Query(20, ge=2, le=250)) -> dict[str, Any]:
    return svc(request).delivery.screen(universe, avg_sessions)
