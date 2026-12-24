"""Controller exposing KDS shift-prep cache endpoints shared across roles and terminals."""

from fastapi import Depends, Query, Request
from fastapi_controllers import delete, get, put, router
from shared.clients.user_auth_client import UserAuthClient
from shared.security.bitmask import (
    INVENTORY_MAN,
    MENU_MANAGE,
    ORDER_CREATE,
    ORDER_PROCESS,
    PAYMENT_MAN,
    RECIPE_MANAGE,
)
from sqlalchemy.orm import Session

from app.core.auth_guard import AuthGuard, get_user_auth_client
from app.core.database import get_db
from app.schemas.availability.kds_shift_prep_schema import (
    KdsShiftPrepResponse,
    KdsShiftPrepUpsertRequest,
)
from app.services.availability.kds_shift_prep_service import KdsShiftPrepService

_KDS_PREP_ROLES = [
    ORDER_PROCESS,
    PAYMENT_MAN,
    ORDER_CREATE,
    INVENTORY_MAN,
    MENU_MANAGE,
    RECIPE_MANAGE,
]


@router(prefix="/api/v1/availability/kds-shift-prep")
class KdsShiftPrepController:
    """Shared PostgreSQL-backed KDS temporary prep memory endpoints."""

    def __init__(
        self,
        db: Session = Depends(get_db),
        auth_client: UserAuthClient = Depends(get_user_auth_client),
    ) -> None:
        """Initialize KdsShiftPrepController with DB session and auth guard."""
        self.service = KdsShiftPrepService(db)
        self.auth = AuthGuard(auth_client)

    @get(
        "",
        response_model=KdsShiftPrepResponse | None,
        summary="Get KDS Shift Prep Cache",
    )
    async def get_kds_shift_prep(
        self,
        request: Request,
        branch_id: str = Query(...),
        shift_date: str = Query(...),
    ) -> KdsShiftPrepResponse | None:
        """Fetch persisted KDS shift-prep state for the active branch and shift date."""
        claims = await self.auth.require_any_permission(request, _KDS_PREP_ROLES)
        self.auth.enforce_branch_scope(claims, branch_id)
        record = self.service.get_session(branch_id, shift_date)
        if record is None:
            return None
        return KdsShiftPrepResponse.model_validate(record)

    @put(
        "",
        response_model=KdsShiftPrepResponse,
        summary="Save KDS Shift Prep Cache",
    )
    async def upsert_kds_shift_prep(
        self,
        body: KdsShiftPrepUpsertRequest,
        request: Request,
    ) -> KdsShiftPrepResponse:
        """Persist confirmed KDS shift-prep quantities without modifying accounting stock."""
        claims = await self.auth.require_any_permission(request, _KDS_PREP_ROLES)
        self.auth.enforce_branch_scope(claims, body.branch_id)
        record = self.service.upsert_session(body)
        return KdsShiftPrepResponse.model_validate(record)

    @delete(
        "",
        summary="Clear KDS Shift Prep Cache",
    )
    async def delete_kds_shift_prep(
        self,
        request: Request,
        branch_id: str = Query(...),
        shift_date: str = Query(...),
    ) -> dict[str, bool]:
        """Clear persisted KDS shift-prep memory for the active branch and shift date."""
        claims = await self.auth.require_any_permission(request, _KDS_PREP_ROLES)
        self.auth.enforce_branch_scope(claims, branch_id)
        deleted = self.service.delete_session(branch_id, shift_date)
        return {"deleted": deleted}
