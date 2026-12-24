"""Shared FastAPI application factory for all services."""

from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from fastapi.routing import APIRouter
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import Engine
from sqlalchemy.sql.schema import MetaData

from shared.app_settings import AppSettingsProtocol
from shared.database import init_db
from shared.metrics.metrics_middleware import MetricsMiddleware
from shared.metrics.registry import create_metrics_bundle
from shared.middleware.error_envelope import register_error_handlers
from shared.middleware.request_id import RequestIDMiddleware

DEFAULT_CORS_ORIGINS: list[str] = [
    "http://localhost",
    "http://localhost:80",
    "http://localhost:5173",
    "http://127.0.0.1",
    "http://127.0.0.1:5173",
]


def parse_cors_origins(raw: str | Sequence[str] | None) -> list[str]:
    """Parse explicit CORS origins and forbid wildcard '*' with credentials."""
    if raw is None:
        return list(DEFAULT_CORS_ORIGINS)
    items = raw.split(",") if isinstance(raw, str) else list(raw)
    cleaned = [origin.strip() for origin in items if origin.strip() and origin.strip() != "*"]
    return cleaned or list(DEFAULT_CORS_ORIGINS)


def create_app(
    settings: AppSettingsProtocol,
    routers: Sequence[APIRouter],
    base_metadata: MetaData,
    get_engine: Callable[[], Engine],
    *,
    title: str | None = None,
    version: str = "1.0.0",
    enable_metrics: bool = True,
    enable_request_id: bool = True,
    enable_error_handlers: bool = True,
    on_startup: Callable[[], None] | None = None,
    cors_origins: str | Sequence[str] | None = None,
    service_name: str | None = None,
) -> FastAPI:
    """Create a FastAPI application with standard observability, CORS, and error handling."""
    app_title = title or settings.PROJECT_NAME
    resolved_service_name = service_name or app_title
    raw_origins = (
        cors_origins if cors_origins is not None else getattr(settings, "CORS_ORIGINS", None)
    )
    allowed_origins = parse_cors_origins(raw_origins)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
        """Run database initialization and service startup hook."""
        if on_startup is not None:
            on_startup()
        else:
            init_db(base_metadata, get_engine())
        yield

    app = FastAPI(
        title=app_title,
        version=version,
        lifespan=lifespan,
    )

    if enable_request_id:
        app.add_middleware(RequestIDMiddleware)

    if enable_metrics:
        metrics_bundle = create_metrics_bundle()
        app.state.metrics = metrics_bundle
        app.add_middleware(
            MetricsMiddleware,
            bundle=metrics_bundle,
            service_name=resolved_service_name,
        )

        @app.get("/metrics")
        async def metrics() -> Response:
            """Expose Prometheus text metrics."""
            return Response(
                content=generate_latest(metrics_bundle.registry),
                media_type=CONTENT_TYPE_LATEST,
            )

    if enable_error_handlers:
        register_error_handlers(app)

    for router in routers:
        app.include_router(router)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "X-Request-ID", "Idempotency-Key", "Authorization"],
    )

    @app.get("/health")
    async def health_check() -> dict[str, str]:
        """Health check endpoint."""
        return {"status": "healthy", "service": app_title}

    return app
