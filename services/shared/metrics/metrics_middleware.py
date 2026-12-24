"""ASGI middleware collecting Prometheus RED metrics with route-template labels."""

import time
from collections.abc import Awaitable, Callable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp

from shared.metrics.context import metrics_context
from shared.metrics.metrics_bundle import MetricsBundle


def _resolve_route_template(request: Request) -> str:
    """Resolve the matched FastAPI/Starlette route template to prevent UUID cardinality."""
    route = request.scope.get("route")
    route_path = getattr(route, "path", None)
    if isinstance(route_path, str) and route_path:
        return route_path
    return "__unmatched__"


def _classify_error_reason(status_code: int) -> str:
    """Map an HTTP error status code to a low-cardinality reason label."""
    if status_code == 401:
        return "unauthorized"
    if status_code == 403:
        return "forbidden"
    if status_code == 404:
        return "not_found"
    if status_code == 409:
        return "conflict"
    if status_code == 422:
        return "validation"
    if status_code == 429:
        return "rate_limited"
    if status_code >= 500:
        return "server_error"
    return "client_error"


class MetricsMiddleware(BaseHTTPMiddleware):
    """Collect RED metrics per service using route-template path labels."""

    def __init__(
        self,
        app: ASGIApp,
        bundle: MetricsBundle,
        service_name: str = "service",
    ) -> None:
        """Initialize the middleware bound to an explicit MetricsBundle."""
        super().__init__(app)
        self.bundle = bundle
        self.service_name = service_name

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        """Observe request count, latency, concurrency, and 4xx/5xx error rate."""
        method = request.method
        start_time = time.perf_counter()
        status_code = 500
        in_progress_path = "__pending__"
        self.bundle.http_requests_in_progress.labels(
            service=self.service_name,
            method=method,
            path=in_progress_path,
        ).inc()

        try:
            with metrics_context(self.bundle):
                response = await call_next(request)
            status_code = response.status_code
            return response
        finally:
            duration = time.perf_counter() - start_time
            route_path = _resolve_route_template(request)

            self.bundle.http_requests_in_progress.labels(
                service=self.service_name,
                method=method,
                path=in_progress_path,
            ).dec()
            self.bundle.http_request_duration_seconds.labels(
                service=self.service_name,
                method=method,
                path=route_path,
            ).observe(duration)
            self.bundle.http_requests_total.labels(
                service=self.service_name,
                method=method,
                path=route_path,
                status=str(status_code),
            ).inc()
            if status_code >= 400:
                self.bundle.http_request_errors_total.labels(
                    service=self.service_name,
                    method=method,
                    path=route_path,
                    status=str(status_code),
                    reason=_classify_error_reason(status_code),
                ).inc()
