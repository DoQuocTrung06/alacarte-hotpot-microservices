"""Unit tests for BaseClient and UserAuthClient cookie forwarding and error mapping."""

import httpx
import pytest
from fastapi import HTTPException
from pydantic import BaseModel

from shared.clients.base import BaseClient
from shared.clients.user_auth_client import UserAuthClient

pytestmark = pytest.mark.unit


class EchoModel(BaseModel):
    """Simple Pydantic response model for BaseClient tests."""

    ok: bool


@pytest.mark.asyncio
async def test_user_auth_client_forwards_cookies_and_request_id() -> None:
    """Verify UserAuthClient calls /api/v1/auth/verify with forwarded cookies and X-Request-ID."""
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["cookie"] = request.headers.get("cookie")
        captured["request_id"] = request.headers.get("x-request-id")
        return httpx.Response(
            200,
            json={
                "sub": "u-1",
                "email": "admin@hotpot.vn",
                "role_name": "IT_ADMIN",
                "permissions_bitmask": 4007,
                "branch_id": "b-1",
                "session_id": "s-1",
                "exp": 1999999999,
                "iat": 1700000000,
            },
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as raw_client:
        auth_client = UserAuthClient(base_url="http://user-auth-service", client=raw_client)
        claims = await auth_client.verify_session(
            cookies={"access_token": "jwt-cookie"},
            request_id="req-123",
        )
        assert claims.role_name == "IT_ADMIN"
        assert claims.permissions_bitmask == 4007
        assert claims.branch_id == "b-1"
        assert captured["path"] == "/api/v1/auth/verify"
        assert captured["cookie"] == "access_token=jwt-cookie"
        assert captured["request_id"] == "req-123"


@pytest.mark.asyncio
async def test_base_client_error_translation() -> None:
    """Verify upstream 4xx, 5xx, timeout, and connection errors map to HTTPException."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/not-found":
            return httpx.Response(
                404,
                json={"error": {"code": "ITEM_NOT_FOUND", "message": "Missing"}},
            )
        if request.url.path == "/server-err":
            return httpx.Response(500, json={"detail": "boom"})
        if request.url.path == "/timeout":
            raise httpx.ReadTimeout("timed out")
        if request.url.path == "/offline":
            raise httpx.ConnectError("refused")
        return httpx.Response(200, json={"ok": True})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as raw_client:
        client: BaseClient[EchoModel] = BaseClient(
            base_url="http://peer",
            service_name="peer-service",
            client=raw_client,
        )
        ok_model = await client.patch_model("/ok", EchoModel, json={"a": 1})
        assert ok_model.ok is True

        with pytest.raises(HTTPException) as exc_404:
            await client.get_model("/not-found", EchoModel)
        assert exc_404.value.status_code == 404

        with pytest.raises(HTTPException) as exc_502:
            await client.post_model("/server-err", EchoModel, json={})
        assert exc_502.value.status_code == 502

        with pytest.raises(HTTPException) as exc_504:
            await client.get("/timeout")
        assert exc_504.value.status_code == 504

        with pytest.raises(HTTPException) as exc_503:
            await client.delete("/offline")
        assert exc_503.value.status_code == 503
