"""WasteDisposalService for recording ingredient waste and disposal (UC-039)."""

from decimal import Decimal

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.models.ingredient import Ingredient
from app.models.stock import Stock
from app.models.stock_ledger import StockLedger
from app.models.stock_ledger_type import StockLedgerType
from app.models.waste_disposal import WasteDisposal
from app.schemas.waste.waste_disposal_create_request import WasteDisposalCreateRequest
from app.services.warehouse.warehouse_service import WarehouseService


class WasteDisposalService:
    """Record waste disposal events with stock deduction and ledger audit trail."""

    def __init__(self, db: Session) -> None:
        """Initialize WasteDisposalService with DB session."""
        self.db = db
        self.warehouse_service = WarehouseService(db)

    def list_disposals(self, branch_id: str | None = None) -> list[WasteDisposal]:
        """List waste disposal vouchers optionally filtered by branch MAIN warehouse."""
        query = self.db.query(WasteDisposal)
        if branch_id:
            main_wh = self.warehouse_service.get_main_warehouse(branch_id)
            query = query.filter(WasteDisposal.warehouse_id == main_wh.id)
        return query.order_by(WasteDisposal.created_at.desc()).all()

    def create_disposal(
        self,
        data: WasteDisposalCreateRequest,
        *,
        disposed_by: str,
    ) -> WasteDisposal:
        """Create a waste disposal record, deduct stock from MAIN, and create ledger entry."""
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

        stock = (
            self.db.query(Stock)
            .filter(
                Stock.warehouse_id == warehouse.id,
                Stock.ingredient_id == ingredient.id,
                Stock.is_deleted.is_(False),
            )
            .first()
        )
        if stock is None or (stock.quantity_on_hand - stock.reserved_quantity) < data.quantity:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "INSUFFICIENT_AVAILABLE_STOCK",
                    "message": "Waste disposal quantity exceeds available stock",
                },
            )

        before = stock.quantity_on_hand
        stock.quantity_on_hand = before - data.quantity
        stock.version += 1

        # Find supplier_sku and supplier_item_name from latest INBOUND ledger entry
        source_ledger = (
            self.db.query(StockLedger)
            .filter(
                StockLedger.warehouse_id == warehouse.id,
                StockLedger.ingredient_id == ingredient.id,
                StockLedger.change_type == StockLedgerType.INBOUND,
                StockLedger.is_deleted.is_(False),
            )
            .order_by(StockLedger.created_at.desc())
            .first()
        )

        supplier_sku = source_ledger.supplier_sku if source_ledger else None
        supplier_item_name = source_ledger.supplier_item_name if source_ledger else None

        ledger = StockLedger(
            stock_id=stock.id,
            warehouse_id=warehouse.id,
            ingredient_id=ingredient.id,
            change_type=StockLedgerType.WASTE_DISPOSAL,
            quantity_change=-data.quantity,
            balance_before=before,
            balance_after=stock.quantity_on_hand,
            reference_type="WASTE_DISPOSAL",
            reference_id=ingredient.id,
            actor_id=disposed_by,
            reason=f"{data.reason_category}: {data.reason_detail or ''}".strip(": "),
            supplier_sku=supplier_sku,
            supplier_item_name=supplier_item_name,
            is_deleted=False,
        )
        self.db.add(ledger)
        self.db.flush()

        unit_cost = ingredient.unit_cost or Decimal("0.0000")
        loss_value = (data.quantity * unit_cost).quantize(Decimal("0.01"))
        disposal = WasteDisposal(
            warehouse_id=warehouse.id,
            ingredient_id=ingredient.id,
            ledger_id=ledger.id,
            quantity=data.quantity,
            unit_cost=unit_cost,
            loss_value=loss_value,
            reason_category=data.reason_category,
            reason_detail=data.reason_detail,
            disposed_by=disposed_by,
        )
        self.db.add(disposal)
        self.db.flush()
        ledger.reference_id = disposal.id
        self.db.commit()
        self.db.refresh(disposal)
        return disposal
