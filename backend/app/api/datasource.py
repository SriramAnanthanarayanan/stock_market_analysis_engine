"""Data source API: Yahoo (default, educational use) or the user's broker via OpenAlgo."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from ..datasource import DataSourceError
from ..services import Services

router = APIRouter(prefix="/api")


def svc(request: Request) -> Services:
    return request.app.state.services


def _err(exc: DataSourceError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=str(exc))


class OpenAlgoIn(BaseModel):
    host: str | None = Field(None, max_length=300)
    api_key: str | None = Field(None, max_length=512, description="omit or empty: keep the saved key")
    exchange: Literal["NSE"] | None = None
    source: Literal["api", "db"] | None = None
    min_interval_s: float | None = Field(None, ge=0, le=10)
    clear_key: bool = False


class TestIn(BaseModel):
    host: str | None = Field(None, max_length=300)
    api_key: str | None = Field(None, max_length=512)
    symbol: str | None = Field(None, max_length=40, pattern=r"^[A-Za-z0-9&_\-]+$")


class ActivateIn(BaseModel):
    source: Literal["yahoo", "openalgo"]


@router.get("/data-source")
def get_data_source(request: Request, check: bool = True) -> dict[str, Any]:
    return svc(request).datasource.public(check=check)


@router.put("/data-source/openalgo")
def put_openalgo(request: Request, body: OpenAlgoIn) -> dict[str, Any]:
    try:
        return svc(request).datasource.update_openalgo(
            host=body.host, api_key=body.api_key, exchange=body.exchange, source=body.source, min_interval_s=body.min_interval_s, clear_key=body.clear_key
        )
    except DataSourceError as exc:
        raise _err(exc)


@router.post("/data-source/openalgo/test")
def test_openalgo(request: Request, body: TestIn | None = None) -> dict[str, Any]:
    body = body or TestIn()
    try:
        return svc(request).datasource.test_openalgo(host=body.host, api_key=body.api_key, symbol=body.symbol)
    except DataSourceError as exc:
        raise _err(exc)


@router.post("/data-source/activate")
def activate(request: Request, body: ActivateIn) -> dict[str, Any]:
    try:
        return svc(request).datasource.activate(body.source)
    except DataSourceError as exc:
        raise _err(exc)


@router.post("/data-source/connection/check")
def check_connection(request: Request) -> dict[str, Any]:
    return svc(request).datasource.connection(force=True)
