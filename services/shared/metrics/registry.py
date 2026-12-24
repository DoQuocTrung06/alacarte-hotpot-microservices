"""Prometheus metrics factory helpers."""

from prometheus_client import CollectorRegistry

from shared.metrics.metrics_bundle import MetricsBundle
from shared.metrics.metrics_middleware import MetricsMiddleware


def create_metrics_bundle() -> MetricsBundle:
    """Create a fresh isolated MetricsBundle for a FastAPI application."""
    return MetricsBundle()


def create_metrics_registry() -> CollectorRegistry:
    """Create a Prometheus CollectorRegistry populated with standard metrics."""
    return create_metrics_bundle().registry


__all__ = [
    "MetricsBundle",
    "MetricsMiddleware",
    "create_metrics_bundle",
    "create_metrics_registry",
]
