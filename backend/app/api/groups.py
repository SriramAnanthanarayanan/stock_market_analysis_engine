"""Industry group ranking API (app/groups.py, docs/industry-groups.md)."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request

from ..services import Services

router = APIRouter(prefix="/api/groups")

Level = Literal["sector", "industry", "basic_industry"]


def svc(request: Request) -> Services:
    return request.app.state.services


@router.get("")
def groups(request: Request, level: Level = "sector") -> dict[str, Any]:
    """Ranked groups of one level (computed in the background; ``ready`` false at first)."""
    return svc(request).groups.overview(level)


@router.get("/members")
def members(request: Request, level: Level = "sector", group: str = Query(..., min_length=1, max_length=200)) -> dict[str, Any]:
    try:
        return svc(request).groups.members(level, group)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"group {group!r} not found at level {level}")


@router.post("/refresh")
def refresh(request: Request) -> dict[str, Any]:
    return svc(request).groups.start()


@router.get("/classification")
def classification(request: Request) -> dict[str, Any]:
    return svc(request).groups.classification_status()


@router.post("/classification/refresh")
def refresh_classification(request: Request, force: bool = False) -> dict[str, Any]:
    return svc(request).groups.start_classification(force=force)
