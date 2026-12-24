"""Unit tests for shared app_factory, database pooling, metrics, and error envelope."""

from collections.abc import Generator
from dataclasses import dataclass

import pytest
from fastapi import APIRouter, HTTPException, status
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy import Engine, StaticPool
from sqlalchemy.exc import IntegrityError

from shared.app_factory import DEFAULT_CORS_ORIGINS, create_app, parse_cors_origins
from shared.database import Base, create_engine_from_settings, create_get_db, create_session_factory

pytestmark = pytest.mark.unit


@dataclass
class DummySettings:
    """Minimal settings stub implementing AppSettingsProtocol and DatabaseSettingsProtocol."""

    PROJECT_NAME: str = "Shared Probe"
    DATABASE_URL: str = "sqlite:///:memory:"
    CORS_ORIGINS: str = "https://hotpot.example.com, *"


class SamplePayload(BaseModel):
    """Sample payload to trigger FastAPI validation errors."""

    count: int


def test_parse_cors_origins_rejects_wildcard() -> None:
    """Wildcard '*' must never be returned when credentials are enabled."""
    assert parse_cors_origins(None) == DEFAULT_CORS_ORIGINS
    assert parse_cors_origins("*") == DEFAULT_CORS_ORIGINS
    assert parse_cors_origins("https://a.vn, *, https://b.vn") == [
        "https://a.vn",
        "https://b.vn",
    ]


def test_engine_uses_static_pool_only_for_memory_sqlite() -> None:
    """In-memory SQLite uses StaticPool while non-memory URLs use standard pooling."""
    mem_engine = create_engine_from_settings(DummySettings(DATABASE_URL="sqlite:///:memory:"))
    assert isinstance(mem_engine.pool, StaticPool)
    mem_engine.dispose()

    file_engine = create_engine_from_settings(
        DummySettings(DATABASE_URL="sqlite:///./tmp_probe_unused.db")
    )
    assert not isinstance(file_engine.pool, StaticPool)
    file_engine.dispose()


def test_app_factory_metrics_request_id_and_error_envelopes() -> None:
    """Verify nested error envelope, 409 IntegrityError, route-template metrics, and health."""
    settings = DummySettings()
    engine: Engine = create_engine_from_settings(settings)
    session_factory = create_session_factory(engine)
    get_db = create_get_db(session_factory)
    db_gen: Generator[object, None, None] = get_db()
    assert next(db_gen) is not None
    db_gen.close()

    router = APIRouter(prefix="/api/v1")

    @router.get("/items/{item_id}")
    async def get_item(item_id: str) -> dict[str, str]:
        return {"item_id": item_id}

    @router.post("/validate")
    async def validate_item(payload: SamplePayload) -> dict[str, int]:
        return {"count": payload.count}

    @router.get("/http-err")
    async def http_err() -> None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "ROLE_FORBIDDEN", "message": "Denied", "details": {"role": "STAFF"}},
        )

    @router.get("/integrity-err")
    async def integrity_err() -> None:
        raise IntegrityError("INSERT", {}, Exception("UNIQUE constraint failed"))

    @router.get("/boom")
    async def boom() -> None:
        raise RuntimeError("sensitive trace")

    started: list[bool] = []
    app = create_app(
        settings=settings,
        routers=[router],
        base_metadata=Base.metadata,
        get_engine=lambda: engine,
        on_startup=lambda: started.append(True),
        service_name="shared-probe",
    )

    with TestClient(app, raise_server_exceptions=False) as client:
        assert started == [True]

        health = client.get("/health", headers={"X-Request-ID": "custom-req-id-not-uuid"})
        assert health.status_code == 200
        assert health.headers["X-Request-ID"] == "custom-req-id-not-uuid"

        item_resp = client.get("/api/v1/items/12345678-1234-1234-1234-123456789abc")
        assert item_resp.status_code == 200

        val_resp = client.post("/api/v1/validate", json={"count": "bad"})
        assert val_resp.status_code == 422
        assert val_resp.json()["error"]["code"] == "VALIDATION_ERROR"

        forb_resp = client.get("/api/v1/http-err")
        assert forb_resp.status_code == 403
        assert forb_resp.json()["error"]["code"] == "ROLE_FORBIDDEN"
        assert forb_resp.json()["error"]["details"] == {"role": "STAFF"}

        conflict_resp = client.get("/api/v1/integrity-err")
        assert conflict_resp.status_code == 409
        assert conflict_resp.json()["error"]["code"] == "CONFLICT"

        boom_resp = client.get("/api/v1/boom")
        assert boom_resp.status_code == 500
        assert boom_resp.json()["error"]["code"] == "INTERNAL_SERVER_ERROR"
        assert "sensitive trace" not in boom_resp.text

        metrics_resp = client.get("/metrics")
        assert metrics_resp.status_code == 200
        assert "/api/v1/items/{item_id}" in metrics_resp.text
        assert "12345678-1234-1234-1234-123456789abc" not in metrics_resp.text
        assert "http_request_errors_total" in metrics_resp.text

    engine.dispose()
