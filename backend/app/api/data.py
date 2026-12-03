"""Data status, data health and debug-log export (app/datastatus.py)."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Query, Request
from fastapi.responses import Response

from .. import datastatus as ds
from ..services import Services
from ..timeutil import now_ist

router = APIRouter(prefix="/api/data")

Interval = Literal["1d", "1wk", "1h"]


def svc(request: Request) -> Services:
    return request.app.state.services


@router.get("/status")
def data_status(request: Request) -> dict[str, Any]:
    """Download coverage per interval (active data source) + the other data sets."""
    return ds.coverage(svc(request))


@router.get("/symbols")
def data_symbols(
    request: Request,
    interval: Interval = "1d",
    state: str | None = Query(None, description="comma-separated: ok, stale, missing, error, other_source"),
    q: str | None = Query(None, max_length=60),
) -> dict[str, Any]:
    s = svc(request)
    rows = ds.symbol_rows(s, interval)
    summary = ds.interval_summary(s, interval, rows=rows)
    if state:
        want = {x.strip() for x in state.split(",") if x.strip()}
        rows = [r for r in rows if r["state"] in want]
    if q:
        needle = q.strip().upper()
        rows = [r for r in rows if needle in r["symbol"] or needle in (r["company"] or "").upper()]
    return {"interval": interval, "summary": summary, "states": ds.STATE_LABELS, "count": len(rows), "items": rows}


@router.get("/errors")
def data_errors(request: Request, limit: int = Query(200, ge=1, le=2000)) -> dict[str, Any]:
    return ds.recent_errors(svc(request), limit)


@router.get("/health")
def data_health(request: Request, interval: Interval = "1d") -> dict[str, Any]:
    return svc(request).health.status(interval)


@router.post("/health/run")
def run_health(request: Request, interval: Interval = "1d") -> dict[str, Any]:
    return svc(request).health.start(interval)


@router.get("/logs/export")
def export_logs(request: Request) -> Response:
    data = ds.export_zip(svc(request))
    name = f"pas-debug-{now_ist():%Y%m%d-%H%M}.zip"
    return Response(content=data, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{name}"'})
