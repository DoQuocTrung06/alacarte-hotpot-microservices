"""Base AuthGuard implementation shared by all services."""

from collections.abc import Sequence

from fastapi import HTTPException, Request, status

from shared.auth_error_codes import AuthErrorCodes
from shared.clients.user_auth_client import UserAuthClient
from shared.security.bitmask import has_any_permission, has_permission
from shared.security.user_claims import UserClaims


class AuthGuardBase:
    """Base class for authentication and RBAC enforcement."""

    cookie_names: Sequence[str] | None = None
    allow_none_branch_id: bool = False
    error_codes: AuthErrorCodes = AuthErrorCodes()

    def __init__(self, auth_client: UserAuthClient) -> None:
        """Initialize the base auth guard with a session verification client."""
        self.auth_client = auth_client

    def _extract_cookies(self, request: Request) -> dict[str, str]:
        """Extract configured cookies from the incoming request."""
        if self.cookie_names is None:
            return dict(request.cookies)
        return {
            name: request.cookies[name] for name in self.cookie_names if name in request.cookies
        }

    async def verify_optional(self, request: Request) -> UserClaims | None:
        """Verify session cookies if present; return None when anonymous or expired."""
        cookies = self._extract_cookies(request)
        if not cookies:
            return None
        request_id = getattr(request.state, "request_id", None)
        try:
            return await self.auth_client.verify_session(
                cookies=cookies,
                request_id=str(request_id) if request_id is not None else None,
            )
        except HTTPException as exc:
            if exc.status_code == status.HTTP_401_UNAUTHORIZED:
                return None
            raise

    async def get_optional_claims(self, request: Request) -> UserClaims | None:
        """Return optional claims using the payment/promotion method name."""
        return await self.verify_optional(request)

    async def verify(self, request: Request) -> UserClaims:
        """Require valid session cookies and return live claims."""
        claims = await self.verify_optional(request)
        if claims is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={
                    "code": self.error_codes.AUTH_REQUIRED,
                    "message": self.error_codes.DEFAULT_MESSAGES[self.error_codes.AUTH_REQUIRED],
                },
            )
        return claims

    async def require_authenticated(self, request: Request) -> UserClaims:
        """Require authentication using the payment/promotion method name."""
        return await self.verify(request)

    async def require_permission(self, request: Request, required_bit: int) -> UserClaims:
        """Require authenticated caller holding the exact permission bit."""
        claims = await self.verify(request)
        if not has_permission(claims.permissions_bitmask, required_bit):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": self.error_codes.INSUFFICIENT_PERMISSION,
                    "message": self.error_codes.DEFAULT_MESSAGES[
                        self.error_codes.INSUFFICIENT_PERMISSION
                    ],
                },
            )
        return claims

    async def require_any_permission(
        self,
        request: Request,
        required_bits: list[int],
    ) -> UserClaims:
        """Require authenticated caller holding at least one listed permission bit."""
        claims = await self.verify(request)
        if not has_any_permission(claims.permissions_bitmask, required_bits):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": self.error_codes.INSUFFICIENT_PERMISSION,
                    "message": self.error_codes.DEFAULT_MESSAGES[
                        self.error_codes.INSUFFICIENT_PERMISSION
                    ],
                },
            )
        return claims

    @classmethod
    def _raise_branch_scope_error(cls) -> None:
        """Raise the configured branch-scope authorization error."""
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": cls.error_codes.BRANCH_SCOPE_FORBIDDEN,
                "message": cls.error_codes.DEFAULT_MESSAGES[cls.error_codes.BRANCH_SCOPE_FORBIDDEN],
            },
        )

    @staticmethod
    def enforce_branch_scope(
        claims: UserClaims, branch_id: str | None, allow_none_branch_id: bool = False
    ) -> None:
        """Enforce branch isolation for branch-bound staff accounts."""
        if claims.branch_id is None:
            return
        if branch_id is None:
            if allow_none_branch_id:
                return
            AuthGuardBase._raise_branch_scope_error()
        if claims.branch_id != branch_id:
            AuthGuardBase._raise_branch_scope_error()
