"""User Auth Service HTTP client forwarding HttpOnly session cookies."""

import httpx

from shared.clients.base import BaseClient
from shared.security.user_claims import UserClaims


class UserAuthClient(BaseClient[UserClaims]):
    """Client verifying HttpOnly cookie sessions against User Auth Service."""

    def __init__(
        self,
        base_url: str | None = None,
        *,
        timeout: float = 5.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        """Initialize the User Auth Service client."""
        super().__init__(
            base_url=base_url or "http://user-auth-service:80",
            timeout=timeout,
            service_name="user-auth-service",
            client=client,
        )

    async def verify_session(
        self,
        cookies: dict[str, str],
        *,
        request_id: str | None = None,
    ) -> UserClaims:
        """Verify active HttpOnly session cookies and return live 16-bit RBAC claims."""
        return await self.get_model(
            "/api/v1/auth/verify",
            UserClaims,
            cookies=cookies,
            request_id=request_id,
        )
