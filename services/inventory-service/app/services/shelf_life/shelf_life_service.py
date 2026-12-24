"""ShelfLifeService implementing UC-038 Date label printing, disposal, and voiding."""

from datetime import UTC, datetime, time, timedelta

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.models.ingredient import Ingredient
from app.models.prep_template import PrepTemplate
from app.models.shelf_life_item_type import ShelfLifeItemType
from app.models.shelf_life_label import ShelfLifeLabel
from app.models.shelf_life_label_status import ShelfLifeLabelStatus
from app.models.shelf_life_rule import ShelfLifeRule
from app.models.stock import Stock
from app.schemas.shelf_life.shelf_life_disposal_report_request import (
    ShelfLifeDisposalReportRequest,
)
from app.schemas.shelf_life.shelf_life_label_create_request import (
    ShelfLifeLabelCreateRequest,
)
from app.schemas.shelf_life.shelf_life_label_response import ShelfLifeLabelResponse
from app.services.warehouse.warehouse_service import WarehouseService


class ShelfLifeService:
    """Manages thermal Date label lifecycle ACTIVE -> PENDING_DISPOSAL -> DISPOSED (UC-038)."""

    def __init__(self, db: Session) -> None:
        """Initialize ShelfLifeService with DB session."""
        self.db = db
        self.warehouse_service = WarehouseService(db)

    def _resolve_label_source(
        self,
        data: ShelfLifeLabelCreateRequest,
    ) -> tuple[str, int]:
        """Resolve (ingredient_id, shelf_life_hours) from rule_id or prep_template_id."""
        if data.label_type == ShelfLifeItemType.RAW_OPENED:
            if not data.rule_id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={
                        "code": "RULE_ID_REQUIRED",
                        "message": "Nguyên liệu này chưa được cấu hình quy tắc HSD sau khui.",
                    },
                )
            rule = (
                self.db.query(ShelfLifeRule)
                .filter(
                    ShelfLifeRule.id == data.rule_id,
                    ShelfLifeRule.is_deleted.is_(False),
                )
                .first()
            )
            if rule is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail={
                        "code": "SHELF_LIFE_RULE_NOT_FOUND",
                        "message": "Rule not found",
                    },
                )
            return rule.ingredient_id, rule.shelf_life_hours

        if not data.prep_template_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "code": "PREP_TEMPLATE_REQUIRED",
                    "message": "prep_template_id required for PREP_BATCH",
                },
            )
        template = (
            self.db.query(PrepTemplate)
            .filter(
                PrepTemplate.id == data.prep_template_id,
                PrepTemplate.is_deleted.is_(False),
            )
            .first()
        )
        if template is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "code": "PREP_TEMPLATE_NOT_FOUND",
                    "message": "Prep template not found",
                },
            )
        if template.source_ingredient_id is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "code": "PREP_TEMPLATE_INVALID",
                    "message": "Prep template missing source ingredient",
                },
            )
        return template.source_ingredient_id, template.prep_shelf_life_hours

    def create_label(
        self,
        data: ShelfLifeLabelCreateRequest,
        *,
        printed_by: str,
    ) -> ShelfLifeLabel:
        """Create an ACTIVE Date label computing effective_expiry = min(primary, secondary).

        Uses MAIN warehouse to read primary expiry date.
        """
        warehouse = self.warehouse_service.get_main_warehouse(data.branch_id)
        ingredient_id, hours = self._resolve_label_source(data)
        prepared_at = data.prepared_at or datetime.now(UTC)
        if prepared_at.tzinfo is None:
            prepared_at = prepared_at.replace(tzinfo=UTC)
        secondary_expiry = prepared_at + timedelta(hours=hours)

        stock = (
            self.db.query(Stock)
            .filter(
                Stock.warehouse_id == warehouse.id,
                Stock.ingredient_id == ingredient_id,
                Stock.is_deleted.is_(False),
            )
            .first()
        )
        effective_expiry = secondary_expiry
        if stock is not None and stock.primary_expiry_date is not None:
            primary_dt = datetime.combine(stock.primary_expiry_date, time(23, 59, 59), tzinfo=UTC)
            effective_expiry = min(primary_dt, secondary_expiry)

        label = ShelfLifeLabel(
            rule_id=data.rule_id,
            prep_template_id=data.prep_template_id,
            ingredient_id=ingredient_id,
            branch_id=data.branch_id,
            label_type=data.label_type,
            batch_qty_label=data.batch_qty_label,
            deduct_stock_qty=data.deduct_stock_qty,
            status=ShelfLifeLabelStatus.ACTIVE,
            printed_by=printed_by,
            prepared_at=prepared_at,
            effective_expiry_at=effective_expiry,
            is_deleted=False,
        )
        self.db.add(label)
        self.db.commit()
        self.db.refresh(label)
        return label

    def get_label_by_id(self, label_id: str) -> ShelfLifeLabel | None:
        """Return a non-deleted ShelfLifeLabel by UUID."""
        return (
            self.db.query(ShelfLifeLabel)
            .filter(ShelfLifeLabel.id == label_id, ShelfLifeLabel.is_deleted.is_(False))
            .first()
        )

    def report_disposal(
        self,
        label_id: str,
        data: ShelfLifeDisposalReportRequest,
    ) -> ShelfLifeLabel:
        """Transition label ACTIVE -> PENDING_DISPOSAL when kitchen flags expired batch."""
        label = self.get_label_by_id(label_id)
        if label is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "code": "LABEL_NOT_FOUND",
                    "message": "Shelf life label not found",
                },
            )
        if label.status != ShelfLifeLabelStatus.ACTIVE:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "INVALID_LABEL_STATE",
                    "message": "Only ACTIVE labels can be reported for disposal",
                },
            )
        label.status = ShelfLifeLabelStatus.PENDING_DISPOSAL
        label.disposal_note = data.disposal_note
        label.reported_at = datetime.now(UTC)
        self.db.commit()
        self.db.refresh(label)
        return label

    def resolve_item_name(self, label: ShelfLifeLabel) -> str | None:
        """Resolve display item name (prep template or ingredient with code) for a label."""
        if label.prep_template_id:
            tpl = (
                self.db.query(PrepTemplate)
                .filter(PrepTemplate.id == label.prep_template_id)
                .first()
            )
            if tpl is not None:
                return f"{tpl.name} ({tpl.code})" if tpl.code else tpl.name
        ing = self.db.query(Ingredient).filter(Ingredient.id == label.ingredient_id).first()
        if ing is not None:
            return f"{ing.name} ({ing.sku})" if ing.sku else ing.name
        return None

    def serialize_label(self, label: ShelfLifeLabel) -> ShelfLifeLabelResponse:
        """Serialize a ShelfLifeLabel ORM row with resolved item_name."""
        resp = ShelfLifeLabelResponse.model_validate(label)
        return resp.model_copy(update={"item_name": self.resolve_item_name(label)})

    def approve_disposal(self, label_id: str, *, approved_by: str) -> ShelfLifeLabel:
        """Approve paper label disposal (PENDING_DISPOSAL -> DISPOSED) without deducting stock."""
        label = self.get_label_by_id(label_id)
        if label is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "code": "LABEL_NOT_FOUND",
                    "message": "Shelf life label not found",
                },
            )
        if label.status != ShelfLifeLabelStatus.PENDING_DISPOSAL:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "INVALID_LABEL_STATE",
                    "message": "Label must be PENDING_DISPOSAL before approval",
                },
            )
        label.status = ShelfLifeLabelStatus.DISPOSED
        label.disposed_by = approved_by
        label.disposed_at = datetime.now(UTC)
        self.db.commit()
        self.db.refresh(label)
        return label

    def void_label(self, label_id: str) -> None:
        """Void a misprinted label before approval without changing stock (UC-038 AF 4a)."""
        label = self.get_label_by_id(label_id)
        if label is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "code": "LABEL_NOT_FOUND",
                    "message": "Shelf life label not found",
                },
            )
        if label.status == ShelfLifeLabelStatus.DISPOSED:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "LABEL_ALREADY_DISPOSED",
                    "message": "Cannot void disposed label",
                },
            )
        label.status = ShelfLifeLabelStatus.VOIDED
        label.is_deleted = True
        self.db.commit()
