"""StocktakeController implementing UC-023 stocktake counting and end-of-day closing."""

from fastapi import Depends, HTTPException, Query, Request, status
from fastapi_controllers import get, post, router
from shared.clients.user_auth_client import UserAuthClient
from shared.security.bitmask import INVENTORY_MAN
from sqlalchemy.orm import Session

from app.core.auth_guard import AuthGuard, get_user_auth_client
from app.core.database import get_db
from app.models.warehouse_type import WarehouseType
from app.schemas.stock.monthly_shrinkage_reset_request import (
    MonthlyShrinkageResetRequest,
)
from app.schemas.stock.monthly_shrinkage_summary_response import (
    MonthlyShrinkageSummaryResponse,
)
from app.schemas.stock.shrinkage_reset_audit_response import ShrinkageResetAuditResponse
from app.schemas.stock.stocktake_close_request import StocktakeCloseRequest
from app.schemas.stock.stocktake_counts_request import StocktakeCountsRequest
from app.schemas.stock.stocktake_create_request import StocktakeCreateRequest
from app.schemas.stock.stocktake_reset_shrinkage_request import (
    StocktakeResetShrinkageRequest,
)
from app.schemas.stock.stocktake_response import StocktakeResponse
from app.services.stock.stocktake_service import StocktakeService
from app.services.warehouse.warehouse_service import WarehouseService


@router(prefix="/api/v1/stocktakes")
class StocktakeController:
    """Warehouse stocktake and end-of-day reconciliation endpoints (UC-023)."""

    def __init__(
        self,
        db: Session = Depends(get_db),
        auth_client: UserAuthClient = Depends(get_user_auth_client),
    ) -> None:
        """Initialize StocktakeController."""
        self.service = StocktakeService(db)
        self.warehouse_service = WarehouseService(db)
        self.auth = AuthGuard(auth_client)

    @get(
        "",
        response_model=list[StocktakeResponse],
        summary="List Stocktake History (UC-023)",
    )
    async def list_stocktakes(
        self,
        request: Request,
        branch_id: str | None = Query(None),
        warehouse_type: WarehouseType | None = Query(None),
    ) -> list[StocktakeResponse]:
        """List stocktake history reports scoped by branch and optionally warehouse type."""
        claims = await self.auth.require_permission(request, INVENTORY_MAN)
        effective_branch = branch_id or claims.branch_id
        if effective_branch is not None:
            self.auth.enforce_branch_scope(claims, effective_branch)
        return [
            StocktakeResponse.model_validate(s)
            for s in self.service.list_stocktakes(
                branch_id=effective_branch,
                warehouse_type=warehouse_type,
            )
        ]

    @get(
        "/shrinkage-summary",
        response_model=MonthlyShrinkageSummaryResponse,
        summary="Get Monthly Combined Shrinkage Summary (Waste + Stocktake)",
    )
    async def get_monthly_shrinkage_summary(
        self,
        request: Request,
        branch_id: str | None = Query(None),
    ) -> MonthlyShrinkageSummaryResponse:
        """Return branch monthly waste + stocktake VND shrinkage against ceiling threshold."""
        claims = await self.auth.require_permission(request, INVENTORY_MAN)
        effective_branch = branch_id or claims.branch_id
        if not effective_branch:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "BRANCH_ID_REQUIRED", "message": "branch_id is required"},
            )
        self.auth.enforce_branch_scope(claims, effective_branch)
        data = self.service.get_monthly_shrinkage_summary(effective_branch)
        return MonthlyShrinkageSummaryResponse.model_validate(data)

    @post(
        "/reset-monthly-shrinkage",
        response_model=MonthlyShrinkageSummaryResponse,
        summary="Reset Monthly Shrinkage Meter (Max Once Per Month)",
    )
    async def reset_monthly_shrinkage(
        self,
        body: MonthlyShrinkageResetRequest,
        request: Request,
    ) -> MonthlyShrinkageSummaryResponse:
        """Reset branch monthly shrinkage meter to 0 (enforcing 1 reset/month + audit log)."""
        claims = await self.auth.require_permission(request, INVENTORY_MAN)
        self.auth.enforce_branch_scope(claims, body.branch_id)
        data = self.service.reset_monthly_shrinkage(
            body.branch_id,
            body.reason,
            actor_id=claims.sub,
        )
        return MonthlyShrinkageSummaryResponse.model_validate(data)

    @get(
        "/{stocktake_id}",
        response_model=StocktakeResponse,
        summary="Get Stocktake (UC-023)",
    )
    async def get_stocktake(self, stocktake_id: str, request: Request) -> StocktakeResponse:
        """Retrieve a single stocktake session within branch scope."""
        claims = await self.auth.require_permission(request, INVENTORY_MAN)
        session = self.service.get_by_id(stocktake_id)
        if session is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "code": "STOCKTAKE_NOT_FOUND",
                    "message": "Stocktake not found",
                },
            )
        warehouse = self.warehouse_service.get_by_id(session.warehouse_id)
        if warehouse is not None:
            self.auth.enforce_branch_scope(claims, warehouse.branch_id)
        return StocktakeResponse.model_validate(session)

    @post(
        "",
        response_model=StocktakeResponse,
        status_code=status.HTTP_201_CREATED,
        summary="Open Stocktake Snapshot (UC-023)",
    )
    async def create_stocktake(
        self,
        body: StocktakeCreateRequest,
        request: Request,
    ) -> StocktakeResponse:
        """Snapshot branch warehouse stock balances and open a stocktake session.

        If warehouse_type is provided, creates stocktake for that specific
        warehouse type (MAIN or KITCHEN). Otherwise, uses the default
        warehouse for the branch.
        """
        claims = await self.auth.require_permission(request, INVENTORY_MAN)
        self.auth.enforce_branch_scope(claims, body.branch_id)
        return StocktakeResponse.model_validate(
            self.service.create_stocktake(body, counted_by=claims.sub)
        )

    @post(
        "/{stocktake_id}/counts",
        response_model=StocktakeResponse,
        summary="Record Physical Stocktake Counts (UC-023)",
    )
    async def record_counts(
        self,
        stocktake_id: str,
        body: StocktakeCountsRequest,
        request: Request,
    ) -> StocktakeResponse:
        """Record counted physical quantities and indirect manual losses."""
        claims = await self.auth.require_permission(request, INVENTORY_MAN)
        existing = self.service.get_by_id(stocktake_id)
        if existing is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "code": "STOCKTAKE_NOT_FOUND",
                    "message": "Stocktake not found",
                },
            )
        warehouse = self.warehouse_service.get_by_id(existing.warehouse_id)
        if warehouse is not None:
            self.auth.enforce_branch_scope(claims, warehouse.branch_id)
        return StocktakeResponse.model_validate(
            self.service.record_counts(stocktake_id, body, counted_by=claims.sub)
        )

    @post(
        "/{stocktake_id}/close",
        response_model=StocktakeResponse,
        summary="Close End-of-Day Stocktake (UC-023)",
    )
    async def close_stocktake(
        self,
        stocktake_id: str,
        body: StocktakeCloseRequest,
        request: Request,
    ) -> StocktakeResponse:
        """Settle consumed BOM holds & manual losses, write ledger, and emit StockReconciled."""
        claims = await self.auth.require_permission(request, INVENTORY_MAN)
        existing = self.service.get_by_id(stocktake_id)
        if existing is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "code": "STOCKTAKE_NOT_FOUND",
                    "message": "Stocktake not found",
                },
            )
        warehouse = self.warehouse_service.get_by_id(existing.warehouse_id)
        if warehouse is not None:
            self.auth.enforce_branch_scope(claims, warehouse.branch_id)
        return StocktakeResponse.model_validate(
            self.service.close_stocktake(stocktake_id, body, closed_by=claims.sub)
        )

    @post(
        "/{stocktake_id}/pull-receipts",
        response_model=StocktakeResponse,
        summary="Pull Daily Receipts for Stocktake",
    )
    async def pull_receipts(self, stocktake_id: str, request: Request) -> StocktakeResponse:
        """Auto-aggregate same-day StockReceipt / PO deliveries into the stocktake session."""
        claims = await self.auth.require_permission(request, INVENTORY_MAN)
        existing = self.service.get_by_id(stocktake_id)
        if existing is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "STOCKTAKE_NOT_FOUND", "message": "Stocktake not found"},
            )
        warehouse = self.warehouse_service.get_by_id(existing.warehouse_id)
        if warehouse is not None:
            self.auth.enforce_branch_scope(claims, warehouse.branch_id)
        return StocktakeResponse.model_validate(self.service.pull_receipts(stocktake_id))

    @post(
        "/{stocktake_id}/pull-exports",
        response_model=StocktakeResponse,
        summary="Pull Daily BOM & Waste Exports for Stocktake",
    )
    async def pull_exports(self, stocktake_id: str, request: Request) -> StocktakeResponse:
        """Auto-aggregate same-day BOM sales and waste disposals into the stocktake session."""
        claims = await self.auth.require_permission(request, INVENTORY_MAN)
        existing = self.service.get_by_id(stocktake_id)
        if existing is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "STOCKTAKE_NOT_FOUND", "message": "Stocktake not found"},
            )
        warehouse = self.warehouse_service.get_by_id(existing.warehouse_id)
        if warehouse is not None:
            self.auth.enforce_branch_scope(claims, warehouse.branch_id)
        return StocktakeResponse.model_validate(self.service.pull_exports(stocktake_id))

    @post(
        "/{stocktake_id}/reset-shrinkage",
        response_model=StocktakeResponse,
        summary="Reset Shrinkage Value with Audit Log",
    )
    async def reset_shrinkage(
        self,
        stocktake_id: str,
        body: StocktakeResetShrinkageRequest,
        request: Request,
    ) -> StocktakeResponse:
        """Reset stocktake shrinkage value to 0 with mandatory reason and accounting audit log."""
        claims = await self.auth.require_permission(request, INVENTORY_MAN)
        existing = self.service.get_by_id(stocktake_id)
        if existing is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "STOCKTAKE_NOT_FOUND", "message": "Stocktake not found"},
            )
        warehouse = self.warehouse_service.get_by_id(existing.warehouse_id)
        if warehouse is not None:
            self.auth.enforce_branch_scope(claims, warehouse.branch_id)
        return StocktakeResponse.model_validate(
            self.service.reset_shrinkage(stocktake_id, body.reason, actor_id=claims.sub)
        )

    @get(
        "/{stocktake_id}/shrinkage-audits",
        response_model=list[ShrinkageResetAuditResponse],
        summary="List Shrinkage Reset Audit Logs",
    )
    async def list_shrinkage_audits(
        self,
        stocktake_id: str,
        request: Request,
    ) -> list[ShrinkageResetAuditResponse]:
        """List accounting audit log records for shrinkage resets."""
        claims = await self.auth.require_permission(request, INVENTORY_MAN)
        existing = self.service.get_by_id(stocktake_id)
        if existing is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "STOCKTAKE_NOT_FOUND", "message": "Stocktake not found"},
            )
        warehouse = self.warehouse_service.get_by_id(existing.warehouse_id)
        if warehouse is not None:
            self.auth.enforce_branch_scope(claims, warehouse.branch_id)
        return [
            ShrinkageResetAuditResponse.model_validate(entry)
            for entry in self.service.list_shrinkage_audits(stocktake_id)
        ]
