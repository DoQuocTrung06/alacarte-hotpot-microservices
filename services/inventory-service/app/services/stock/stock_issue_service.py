"""StockIssueService implementing UC-022 operational issue and double-deduction guard."""

from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.models.hold_status import HoldStatus
from app.models.ingredient import Ingredient
from app.models.stock import Stock
from app.models.stock_hold import StockHold
from app.models.stock_issue import StockIssue
from app.models.stock_issue_status import StockIssueStatus
from app.models.stock_ledger import StockLedger
from app.models.stock_ledger_type import StockLedgerType
from app.schemas.stock.stock_issue_create_request import StockIssueCreateRequest
from app.services.recipe.recipe_service import convert_quantity
from app.services.warehouse.warehouse_service import WarehouseService


class StockIssueService:
    """Manages two-step stock issues and kitchen pick verifications without double deduction."""

    def __init__(self, db: Session) -> None:
        """Initialize StockIssueService with DB session."""
        self.db = db
        self.warehouse_service = WarehouseService(db)

    def get_by_id(self, issue_id: str) -> StockIssue | None:
        """Return a non-deleted stock issue by UUID."""
        return (
            self.db.query(StockIssue)
            .filter(StockIssue.id == issue_id, StockIssue.is_deleted.is_(False))
            .first()
        )

    def list_issues(self, branch_id: str | None = None) -> list[StockIssue]:
        """List stock issues optionally filtered by branch MAIN warehouse."""
        query = self.db.query(StockIssue).filter(StockIssue.is_deleted.is_(False))
        if branch_id:
            main_wh = self.warehouse_service.get_main_warehouse(branch_id)
            query = query.filter(StockIssue.warehouse_id == main_wh.id)
        return query.order_by(StockIssue.created_at.desc()).all()

    def create_issue(self, data: StockIssueCreateRequest, *, issued_by: str) -> StockIssue:
        """Create a DRAFT stock issue/pick document from the branch MAIN warehouse."""
        warehouse = self.warehouse_service.get_main_warehouse(data.branch_id)
        ingredient = (
            self.db.query(Ingredient)
            .filter(Ingredient.id == data.ingredient_id, Ingredient.is_deleted.is_(False))
            .first()
        )
        if ingredient is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "code": "INGREDIENT_NOT_FOUND",
                    "message": "Ingredient not found",
                },
            )
        converted_qty = convert_quantity(data.quantity_issued, data.unit, ingredient.unit)
        issue = StockIssue(
            warehouse_id=warehouse.id,
            ingredient_id=ingredient.id,
            quantity_issued=converted_qty,
            unit=ingredient.unit,
            reference_type=data.reference_type.upper(),
            reference_id=data.reference_id,
            status=StockIssueStatus.DRAFT,
            deducted_stock=False,
            issued_by=issued_by,
            notes=data.notes,
            is_deleted=False,
        )
        self.db.add(issue)
        self.db.commit()
        self.db.refresh(issue)
        return issue

    def confirm_issue(self, issue_id: str, *, confirmed_by: str) -> StockIssue:
        """Confirm issue/pick; skip second deduction if ORDER hold already CONSUMED (UC-022)."""
        issue = self.get_by_id(issue_id)
        if issue is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "code": "STOCK_ISSUE_NOT_FOUND",
                    "message": "Stock issue not found",
                },
            )
        if issue.status == StockIssueStatus.CONFIRMED:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "ISSUE_ALREADY_CONFIRMED",
                    "message": "Issue already confirmed",
                },
            )

        already_consumed = False
        if issue.reference_type == "ORDER":
            consumed_hold = (
                self.db.query(StockHold)
                .filter(
                    StockHold.warehouse_id == issue.warehouse_id,
                    StockHold.ingredient_id == issue.ingredient_id,
                    StockHold.reference_id == issue.reference_id,
                    StockHold.status == HoldStatus.CONSUMED,
                    StockHold.is_deleted.is_(False),
                )
                .first()
            )
            already_consumed = consumed_hold is not None

        if not already_consumed:
            stock = (
                self.db.query(Stock)
                .filter(
                    Stock.warehouse_id == issue.warehouse_id,
                    Stock.ingredient_id == issue.ingredient_id,
                    Stock.is_deleted.is_(False),
                )
                .first()
            )
            if (
                stock is None
                or (stock.quantity_on_hand - stock.reserved_quantity) < issue.quantity_issued
            ):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "code": "INSUFFICIENT_AVAILABLE_STOCK",
                        "message": "Insufficient available stock without violating active holds",
                    },
                )
            before = stock.quantity_on_hand
            stock.quantity_on_hand = before - issue.quantity_issued
            stock.version += 1

            # Find supplier_sku and supplier_item_name from latest INBOUND ledger entry
            source_ledger = (
                self.db.query(StockLedger)
                .filter(
                    StockLedger.warehouse_id == issue.warehouse_id,
                    StockLedger.ingredient_id == issue.ingredient_id,
                    StockLedger.change_type == StockLedgerType.INBOUND,
                    StockLedger.is_deleted.is_(False),
                )
                .order_by(StockLedger.created_at.desc())
                .first()
            )

            supplier_sku = source_ledger.supplier_sku if source_ledger else None
            supplier_item_name = source_ledger.supplier_item_name if source_ledger else None

            self.db.add(
                StockLedger(
                    stock_id=stock.id,
                    warehouse_id=issue.warehouse_id,
                    ingredient_id=issue.ingredient_id,
                    change_type=StockLedgerType.ISSUE,
                    quantity_change=-issue.quantity_issued,
                    balance_before=before,
                    balance_after=stock.quantity_on_hand,
                    reference_type="STOCK_ISSUE",
                    reference_id=issue.id,
                    actor_id=confirmed_by,
                    reason=issue.notes or f"Confirmed issue {issue.reference_type}",
                    supplier_sku=supplier_sku,
                    supplier_item_name=supplier_item_name,
                    is_deleted=False,
                )
            )
            issue.deducted_stock = True

        issue.status = StockIssueStatus.CONFIRMED
        issue.confirmed_by = confirmed_by
        issue.confirmed_at = datetime.now(UTC)
        self.db.commit()
        self.db.refresh(issue)
        return issue
