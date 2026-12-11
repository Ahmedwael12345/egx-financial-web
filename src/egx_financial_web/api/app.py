"""FastAPI entry point for the persisted company dashboard."""

import logging
import os
from time import monotonic
from typing import Annotated
from urllib.parse import urlsplit
from uuid import uuid4

import psycopg
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, PositiveInt
from starlette.exceptions import HTTPException
from starlette.middleware.cors import CORSMiddleware

from ..db.connection import DatabaseSafetyError, TargetTimeouts, bounded_target, connect_target
from ..db.refresh import RefreshPolicy
from .schemas import (
    DashboardResponse,
    ErrorDetail,
    ErrorResponse,
    HealthResponse,
    dashboard_response,
)
from .service import DashboardFailure, DashboardService

_LOG = logging.getLogger(__name__)
_DASHBOARD = "/api/v1/companies/{market}/{ticker}/dashboard"
_DB_UNAVAILABLE = (
    DatabaseSafetyError,
    psycopg.OperationalError,
    psycopg.InterfaceError,
    psycopg.errors.UndefinedTable,
    psycopg.errors.InsufficientPrivilege,
    psycopg.errors.InvalidSchemaName,
)
_ERRORS = {
    "invalid_market": (422, "Market must contain between 1 and 16 characters.", False),
    "invalid_ticker": (
        422,
        "Ticker must be 1 to 32 characters and use the supported ticker format.",
        False,
    ),
    "unsupported_market": (422, "Supported market: EGX.", False),
    "refresh_in_progress": (
        202,
        "A refresh is in progress. Try the dashboard again shortly.",
        True,
    ),
    "refresh_deferred": (503, "A recent refresh was incomplete. Try again shortly.", True),
    "provider_unavailable": (503, "The financial data provider is temporarily unavailable.", True),
    "provider_timeout": (504, "The financial data refresh exceeded its time budget.", True),
    "invalid_provider_response": (
        502,
        "The financial data provider returned an invalid response.",
        False,
    ),
    "no_usable_financial_data": (502, "No usable financial statements are available.", False),
    "database_unavailable": (503, "The financial database is unavailable.", True),
    "internal_error": (500, "The dashboard could not be processed.", False),
    "route_not_found": (404, "The requested API route does not exist.", False),
    "method_not_allowed": (405, "This method is not allowed for the requested route.", False),
}
_DASHBOARD_ERRORS = {status: {"model": ErrorResponse} for status in (202, 422, 500, 502, 503, 504)}
for _status in (202, 503):
    _DASHBOARD_ERRORS[_status]["headers"] = {
        "Retry-After": {
            "description": "Delay in seconds when provided.",
            "schema": {"type": "integer"},
        }
    }


class APISettings(BaseModel):
    cache_ttl_seconds: PositiveInt = 86400
    refresh_lease_seconds: PositiveInt = 180
    refresh_deadline_seconds: PositiveInt = 30
    refresh_retry_cooldown_seconds: PositiveInt = 60
    db_connect_timeout_seconds: PositiveInt = 2
    db_statement_timeout_ms: PositiveInt = 3000
    db_lock_timeout_ms: PositiveInt = 750
    cors_allowed_origins: str = ""

    @classmethod
    def from_environment(cls) -> "APISettings":
        return cls.model_validate(
            {
                field: os.environ[field.upper()]
                for field in cls.model_fields
                if field.upper() in os.environ
            }
        )

    def origins(self) -> list[str]:
        origins = [
            origin.strip() for origin in self.cors_allowed_origins.split(",") if origin.strip()
        ]
        for origin in origins:
            url = urlsplit(origin)
            if (
                url.scheme not in {"http", "https"}
                or not url.hostname
                or url.username is not None
                or url.path
                or url.query
                or url.fragment
                or "*" in origin
            ):
                raise ValueError("CORS_ALLOWED_ORIGINS must contain explicit HTTP origins.")
            _ = url.port
        return origins


def _error(request: Request, code: str, *, field=None, retry_after=None, headers=None):
    status, message, retryable = _ERRORS[code]
    response_headers = dict(headers or {})
    if retry_after is not None:
        response_headers["Retry-After"] = str(retry_after)
    body = ErrorResponse(
        error=ErrorDetail(
            code=code,
            message=message,
            retryable=retryable,
            request_id=request.state.request_id,
            field=field,
        )
    )
    return JSONResponse(body.model_dump(mode="json"), status_code=status, headers=response_headers)


def _check_readiness(timeouts: TargetTimeouts) -> None:
    with bounded_target(timeouts), connect_target() as connection:
        connection.execute("SELECT 1 FROM financial.company LIMIT 1").fetchone()


def create_app(*, settings: APISettings | None = None, service=None, readiness=None) -> FastAPI:
    if level := os.environ.get("LOG_LEVEL", "").strip():
        _LOG.setLevel(level.upper())
        logging.basicConfig()

    settings = APISettings.from_environment() if settings is None else settings
    policy = RefreshPolicy(
        settings.cache_ttl_seconds,
        settings.refresh_lease_seconds,
        settings.refresh_deadline_seconds,
        settings.refresh_retry_cooldown_seconds,
    )
    timeouts = TargetTimeouts(
        settings.db_connect_timeout_seconds,
        settings.db_statement_timeout_ms,
        settings.db_lock_timeout_ms,
    )
    origins = settings.origins()
    dashboard_service = DashboardService(policy, timeouts) if service is None else service

    app = FastAPI(
        title="EGX Financial Intelligence API",
        version="1.0",
        openapi_tags=[
            {
                "name": "Companies",
                "description": "Quarterly financial dashboards and cache status.",
            },
            {"name": "Health", "description": "Process liveness and database readiness."},
        ],
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_methods=["GET"],
        expose_headers=["X-Request-ID", "Retry-After"],
        allow_credentials=False,
    )

    @app.middleware("http")
    async def request_metadata(request: Request, call_next):
        started = monotonic()
        request.state.request_id = uuid4().hex
        try:
            response = await call_next(request)
        except Exception as error:  # noqa: BLE001
            _LOG.error(
                "request_failed request_id=%s error_type=%s",
                request.state.request_id,
                type(error).__name__,
            )
            response = _error(request, "internal_error")
        response.headers["X-Request-ID"] = request.state.request_id
        route = request.scope.get("route")
        if getattr(route, "path", None) == _DASHBOARD:
            response.headers["Cache-Control"] = "no-store"
        _LOG.info(
            "request request_id=%s company=%s status=%s cache=%s refresh=%s duration_ms=%.1f",
            request.state.request_id,
            getattr(request.state, "company", None),
            response.status_code,
            getattr(request.state, "cache", None),
            getattr(request.state, "refresh", None),
            (monotonic() - started) * 1000,
        )
        return response

    @app.exception_handler(DashboardFailure)
    async def dashboard_error(request: Request, error: DashboardFailure):
        request.state.refresh = error.code
        return _error(request, error.code, field=error.field, retry_after=error.retry_after)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, error: HTTPException):
        code = {404: "route_not_found", 405: "method_not_allowed"}.get(
            error.status_code, "internal_error"
        )
        return _error(request, code, headers=error.headers)

    def service_dependency():
        return dashboard_service

    @app.get(
        _DASHBOARD,
        tags=["Companies"],
        response_model=DashboardResponse,
        responses=_DASHBOARD_ERRORS,
        description="Return published quarterly statements and analytics from one accepted capture. "
        "Cold and stale requests may trigger a bounded refresh.",
    )
    def company_dashboard(
        market: str,
        ticker: str,
        request: Request,
        dashboard: Annotated[DashboardService, Depends(service_dependency)],
    ):
        try:
            result = dashboard.get_company_dashboard(market, ticker)
            request.state.company = (result.market, result.ticker)
            request.state.cache = result.cache_outcome
            request.state.refresh = result.refresh_outcome
            return dashboard_response(result)
        except _DB_UNAVAILABLE:
            raise DashboardFailure("database_unavailable") from None
        except DashboardFailure:
            raise
        except Exception as error:  # noqa: BLE001
            _LOG.error(
                "dashboard_failed request_id=%s error_type=%s",
                request.state.request_id,
                type(error).__name__,
            )
            raise DashboardFailure("internal_error") from None

    @app.get("/health/live", tags=["Health"], response_model=HealthResponse)
    async def live():
        return HealthResponse(status="ok")

    @app.get(
        "/health/ready",
        tags=["Health"],
        response_model=HealthResponse,
        responses={503: {"model": ErrorResponse}},
    )
    def ready():
        try:
            if readiness is None:
                _check_readiness(timeouts)
            else:
                readiness()
        except _DB_UNAVAILABLE:
            raise DashboardFailure("database_unavailable") from None
        return HealthResponse(status="ready")

    return app
