"""ShelfLifeController implementing UC-038 rules, prep templates, labels, and disposal."""

from fastapi import Depends, HTTPException, Query, Request, status
from fastapi_controllers import delete, get, post, put, router
from shared.clients.user_auth_client import UserAuthClient
from shared.security.bitmask import INVENTORY_MAN, ORDER_PROCESS, SHELF_LIFE_CONFIG
from sqlalchemy.orm import Session

from app.core.auth_guard import AuthGuard, get_user_auth_client
from app.core.database import get_db
from app.models.shelf_life_item_type import ShelfLifeItemType
from app.schemas.shelf_life.label_template_config_request import (
    LabelTemplateConfigRequest,
)
from app.schemas.shelf_life.label_template_config_response import (
    LabelTemplateConfigResponse,
)
from app.schemas.shelf_life.prep_template_response import PrepTemplateResponse
from app.schemas.shelf_life.prep_template_upsert_request import (
    PrepTemplateUpsertRequest,
)
from app.schemas.shelf_life.shelf_life_catalog_response import ShelfLifeCatalogResponse
from app.schemas.shelf_life.shelf_life_disposal_report_request import (
    ShelfLifeDisposalReportRequest,
)
from app.schemas.shelf_life.shelf_life_label_create_request import (
    ShelfLifeLabelCreateRequest,
)
from app.schemas.shelf_life.shelf_life_label_response import ShelfLifeLabelResponse
from app.schemas.shelf_life.shelf_life_rule_response import ShelfLifeRuleResponse
from app.schemas.shelf_life.shelf_life_rule_upsert_request import (
    ShelfLifeRuleUpsertRequest,
)
from app.services.shelf_life.shelf_life_config_service import ShelfLifeConfigService
from app.services.shelf_life.shelf_life_service import ShelfLifeService


@router(prefix="/api/v1/shelf-life")
class ShelfLifeController:
    """Role-separated shelf-life config (IT_ADMIN), label print (KDS), and approval (MANAGER)."""

    def __init__(
        self,
        db: Session = Depends(get_db),
        auth_client: UserAuthClient = Depends(get_user_auth_client),
    ) -> None:
        """Initialize ShelfLifeController."""
        self.config_service = ShelfLifeConfigService(db)
        self.service = ShelfLifeService(db)
        self.auth = AuthGuard(auth_client)

    @put(
        "/rules",
        response_model=ShelfLifeRuleResponse,
        summary="Upsert Shelf-Life Rule (UC-038)",
    )
    async def upsert_rule(
        self,
        body: ShelfLifeRuleUpsertRequest,
        request: Request,
    ) -> ShelfLifeRuleResponse:
        """Create or update an ingredient shelf-life rule (SHELF_LIFE_CONFIG)."""
        await self.auth.require_permission(request, SHELF_LIFE_CONFIG)
        return ShelfLifeRuleResponse.model_validate(self.config_service.upsert_rule(body))

    @put(
        "/prep-templates",
        response_model=PrepTemplateResponse,
        summary="Upsert Prep Batch Template (UC-038)",
    )
    async def upsert_prep_template(
        self,
        body: PrepTemplateUpsertRequest,
        request: Request,
    ) -> PrepTemplateResponse:
        """Create or update a semi-finished prep batch template (SHELF_LIFE_CONFIG)."""
        await self.auth.require_permission(request, SHELF_LIFE_CONFIG)
        return PrepTemplateResponse.model_validate(self.config_service.upsert_prep_template(body))

    @put(
        "/label-config",
        response_model=LabelTemplateConfigResponse,
        summary="Update Thermal Label Layout Config (UC-038)",
    )
    async def upsert_label_config(
        self,
        body: LabelTemplateConfigRequest,
        request: Request,
    ) -> LabelTemplateConfigResponse:
        """Configure thermal Date label layout fields (SHELF_LIFE_CONFIG)."""
        await self.auth.require_permission(request, SHELF_LIFE_CONFIG)
        return LabelTemplateConfigResponse.model_validate(
            self.config_service.upsert_label_config(body)
        )

    @get(
        "/items",
        response_model=ShelfLifeCatalogResponse,
        summary="List Shelf-Life Rules, Prep Templates, and Labels (UC-038)",
    )
    async def list_items(
        self,
        request: Request,
        branch_id: str | None = Query(None),
        mode: ShelfLifeItemType | None = Query(None),
    ) -> ShelfLifeCatalogResponse:
        """Return shelf-life rules, prep templates, layout config, and tracked branch labels."""
        claims = await self.auth.require_any_permission(
            request,
            [ORDER_PROCESS, INVENTORY_MAN, SHELF_LIFE_CONFIG],
        )
        effective_branch = branch_id or claims.branch_id
        if effective_branch is not None:
            self.auth.enforce_branch_scope(claims, effective_branch)
        return self.config_service.get_catalog(branch_id=effective_branch, mode=mode)

    @post(
        "/labels",
        response_model=ShelfLifeLabelResponse,
        status_code=status.HTTP_201_CREATED,
        summary="Print Thermal Date Label (UC-038)",
    )
    async def create_label(
        self,
        body: ShelfLifeLabelCreateRequest,
        request: Request,
    ) -> ShelfLifeLabelResponse:
        """Create an ACTIVE Date label computing min(primary, secondary) expiry (KDS)."""
        claims = await self.auth.require_any_permission(request, [ORDER_PROCESS, INVENTORY_MAN])
        self.auth.enforce_branch_scope(claims, body.branch_id)
        return self.service.serialize_label(self.service.create_label(body, printed_by=claims.sub))

    @post(
        "/labels/{label_id}/report-disposal",
        response_model=ShelfLifeLabelResponse,
        summary="Report Expired Batch for Disposal Approval (UC-038)",
    )
    async def report_disposal(
        self,
        label_id: str,
        body: ShelfLifeDisposalReportRequest,
        request: Request,
    ) -> ShelfLifeLabelResponse:
        """Flag an ACTIVE batch as PENDING_DISPOSAL for manager approval (KDS)."""
        claims = await self.auth.require_any_permission(request, [ORDER_PROCESS, INVENTORY_MAN])
        existing = self.service.get_label_by_id(label_id)
        if existing is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "code": "LABEL_NOT_FOUND",
                    "message": "Shelf life label not found",
                },
            )
        self.auth.enforce_branch_scope(claims, existing.branch_id)
        return self.service.serialize_label(self.service.report_disposal(label_id, body))

    @post(
        "/labels/{label_id}/approve-disposal",
        response_model=ShelfLifeLabelResponse,
        summary="Approve Expired Batch Disposal and Deduct Stock (UC-038)",
    )
    async def approve_disposal(
        self,
        label_id: str,
        request: Request,
    ) -> ShelfLifeLabelResponse:
        """Approve PENDING_DISPOSAL -> DISPOSED, deducting physical stock (MANAGER)."""
        claims = await self.auth.require_permission(request, INVENTORY_MAN)
        existing = self.service.get_label_by_id(label_id)
        if existing is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "code": "LABEL_NOT_FOUND",
                    "message": "Shelf life label not found",
                },
            )
        self.auth.enforce_branch_scope(claims, existing.branch_id)
        return self.service.serialize_label(
            self.service.approve_disposal(label_id, approved_by=claims.sub)
        )

    @delete(
        "/labels/{label_id}",
        status_code=status.HTTP_204_NO_CONTENT,
        summary="Void Misprinted Thermal Label (UC-038)",
    )
    async def void_label(self, label_id: str, request: Request) -> None:
        """Soft-delete/void a misprinted label without changing stock (SHELF_LIFE_CONFIG)."""
        await self.auth.require_permission(request, SHELF_LIFE_CONFIG)
        self.service.void_label(label_id)
