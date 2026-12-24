"""PurchaseOrderService implementing UC-042 PO create, atomic receive (UC-021), and cancel."""

from datetime import UTC, datetime
from decimal import Decimal

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.models.ingredient import Ingredient
from app.models.purchase_order import PurchaseOrder
from app.models.purchase_order_line import PurchaseOrderLine
from app.models.purchase_order_status import PurchaseOrderStatus
from app.models.stock_receipt import StockReceipt
from app.models.supplier import Supplier
from app.models.supplier_ingredient_sku import SupplierIngredientSku
from app.schemas.procurement.purchase_order_create_request import (
    PurchaseOrderCreateRequest,
)
from app.schemas.procurement.purchase_order_line_input import PurchaseOrderLineInput
from app.schemas.procurement.purchase_order_line_response import (
    PurchaseOrderLineResponse,
)
from app.schemas.procurement.purchase_order_receive_request import (
    PurchaseOrderReceiveRequest,
)
from app.schemas.procurement.purchase_order_response import PurchaseOrderResponse
from app.schemas.stock.stock_receipt_create_request import StockReceiptCreateRequest
from app.schemas.stock.stock_receipt_line_input import StockReceiptLineInput
from app.services.recipe.recipe_service import convert_quantity
from app.services.stock.stock_receipt_service import StockReceiptService
from app.services.warehouse.warehouse_service import WarehouseService


class PurchaseOrderService:
    """Manages purchase order lifecycle: PENDING -> RECEIVED (with receipt+stock) or CANCELLED."""

    def __init__(self, db: Session) -> None:
        """Initialize PurchaseOrderService with DB session."""
        self.db = db
        self.warehouse_service = WarehouseService(db)
        self.receipt_service = StockReceiptService(db)

    def _serialize(self, po: PurchaseOrder) -> PurchaseOrderResponse:
        """Serialize a PurchaseOrder with its lines and linked StockReceipt ID."""
        lines = (
            self.db.query(PurchaseOrderLine)
            .filter(PurchaseOrderLine.purchase_order_id == po.id)
            .all()
        )
        receipt = (
            self.db.query(StockReceipt)
            .filter(
                StockReceipt.purchase_order_id == po.id,
                StockReceipt.is_deleted.is_(False),
            )
            .first()
        )
        return PurchaseOrderResponse(
            id=po.id,
            branch_id=po.branch_id,
            warehouse_id=po.warehouse_id,
            supplier_id=po.supplier_id,
            order_date=po.order_date,
            expected_date=po.expected_date,
            received_at=po.received_at,
            status=po.status,
            order_note=po.order_note,
            receipt_id=receipt.id if receipt is not None else None,
            lines=[PurchaseOrderLineResponse.model_validate(line) for line in lines],
            created_at=po.created_at,
            updated_at=po.updated_at,
        )

    def get_by_id(self, po_id: str) -> PurchaseOrder | None:
        """Return a non-deleted PurchaseOrder by UUID."""
        return (
            self.db.query(PurchaseOrder)
            .filter(PurchaseOrder.id == po_id, PurchaseOrder.is_deleted.is_(False))
            .first()
        )

    def get_response_by_id(self, po_id: str) -> PurchaseOrderResponse | None:
        """Return serialized PurchaseOrderResponse or None."""
        po = self.get_by_id(po_id)
        return self._serialize(po) if po is not None else None

    def list_purchase_orders(
        self,
        *,
        branch_id: str | None = None,
        po_status: PurchaseOrderStatus | None = None,
    ) -> list[PurchaseOrderResponse]:
        """List non-deleted purchase orders filtered by branch and status."""
        query = self.db.query(PurchaseOrder).filter(PurchaseOrder.is_deleted.is_(False))
        if branch_id:
            query = query.filter(PurchaseOrder.branch_id == branch_id)
        if po_status is not None:
            query = query.filter(PurchaseOrder.status == po_status)
        orders = query.order_by(PurchaseOrder.created_at.desc()).all()
        return [self._serialize(po) for po in orders]

    def _resolve_line_ingredient_id(
        self,
        supplier_id: str,
        ingredient_id: str | None,
        supplier_sku: str | None,
        supplier_item_name: str | None = None,
    ) -> tuple[str, str | None, str | None]:
        """Resolve internal ingredient_id and auto-save or reuse supplier SKU mapping."""
        clean_sku = supplier_sku.strip() if supplier_sku and supplier_sku.strip() else None
        clean_name = (
            supplier_item_name.strip()
            if supplier_item_name and supplier_item_name.strip()
            else None
        )
        if ingredient_id:
            if clean_sku:
                mapping = (
                    self.db.query(SupplierIngredientSku)
                    .filter(
                        SupplierIngredientSku.supplier_id == supplier_id,
                        SupplierIngredientSku.supplier_sku == clean_sku,
                    )
                    .first()
                )
                if mapping is None:
                    mapping = SupplierIngredientSku(
                        supplier_id=supplier_id,
                        ingredient_id=ingredient_id,
                        supplier_sku=clean_sku,
                        supplier_item_name=clean_name,
                        is_deleted=False,
                    )
                    self.db.add(mapping)
                    self.db.flush()
                    return ingredient_id, clean_sku, mapping.supplier_item_name
                if not mapping.is_deleted and mapping.ingredient_id != ingredient_id:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail={
                            "code": "SKU_INGREDIENT_MISMATCH",
                            "message": (
                                f"Supplier SKU '{clean_sku}' maps to ingredient "
                                f"'{mapping.ingredient_id}', not '{ingredient_id}'"
                            ),
                        },
                    )
                if mapping.is_deleted:
                    mapping.ingredient_id = ingredient_id
                    mapping.is_deleted = False
                if clean_name and not mapping.supplier_item_name:
                    mapping.supplier_item_name = clean_name
                return ingredient_id, clean_sku, mapping.supplier_item_name
            saved = (
                self.db.query(SupplierIngredientSku)
                .filter(
                    SupplierIngredientSku.supplier_id == supplier_id,
                    SupplierIngredientSku.ingredient_id == ingredient_id,
                    SupplierIngredientSku.is_deleted.is_(False),
                )
                .order_by(SupplierIngredientSku.updated_at.desc())
                .first()
            )
            if saved is not None:
                return ingredient_id, saved.supplier_sku, saved.supplier_item_name
            return ingredient_id, None, None
        if clean_sku:
            mapping = (
                self.db.query(SupplierIngredientSku)
                .filter(
                    SupplierIngredientSku.supplier_id == supplier_id,
                    SupplierIngredientSku.supplier_sku == clean_sku,
                    SupplierIngredientSku.is_deleted.is_(False),
                )
                .first()
            )
            if mapping is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={
                        "code": "SUPPLIER_SKU_NOT_MAPPED",
                        "message": f"Supplier SKU '{clean_sku}' is not mapped to an ingredient",
                    },
                )
            return mapping.ingredient_id, clean_sku, mapping.supplier_item_name
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "INGREDIENT_OR_SKU_REQUIRED",
                "message": "Each PO line requires ingredient_id or mapped supplier_sku",
            },
        )

    def create(
        self,
        data: PurchaseOrderCreateRequest,
        *,
        idempotency_key: str | None = None,
    ) -> tuple[PurchaseOrderResponse, bool]:
        """Create a PENDING purchase order idempotently for an active supplier (UC-042)."""
        if idempotency_key:
            existing = (
                self.db.query(PurchaseOrder)
                .filter(
                    PurchaseOrder.idempotency_key == idempotency_key,
                    PurchaseOrder.is_deleted.is_(False),
                )
                .first()
            )
            if existing is not None:
                return self._serialize(existing), False

        supplier = (
            self.db.query(Supplier)
            .filter(Supplier.id == data.supplier_id, Supplier.is_deleted.is_(False))
            .first()
        )
        if supplier is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "SUPPLIER_NOT_FOUND", "message": "Supplier not found"},
            )
        if not supplier.is_active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "SUPPLIER_INACTIVE", "message": "Supplier is inactive"},
            )
        warehouse = self.warehouse_service.get_default_for_branch(data.branch_id)
        resolved_lines: list[tuple[str, PurchaseOrderLineInput, str | None, str | None]] = []
        for line in data.lines:
            target_ing_id = line.ingredient_id
            if target_ing_id is not None:
                ing_exists = (
                    self.db.query(Ingredient.id)
                    .filter(
                        Ingredient.id == target_ing_id,
                        Ingredient.is_deleted.is_(False),
                    )
                    .first()
                )
                if ing_exists is None:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail={
                            "code": "INGREDIENT_NOT_FOUND",
                            "message": f"Ingredient '{target_ing_id}' not found",
                        },
                    )
            resolved_ing_id, resolved_sku, resolved_item_name = self._resolve_line_ingredient_id(
                supplier.id,
                target_ing_id,
                line.supplier_sku,
                line.supplier_item_name,
            )
            ingredient = (
                self.db.query(Ingredient)
                .filter(
                    Ingredient.id == resolved_ing_id,
                    Ingredient.is_deleted.is_(False),
                )
                .first()
            )
            if ingredient is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail={
                        "code": "INGREDIENT_NOT_FOUND",
                        "message": f"Ingredient '{resolved_ing_id}' not found",
                    },
                )
            convert_quantity(line.ordered_qty, line.unit, ingredient.unit)
            resolved_lines.append((resolved_ing_id, line, resolved_sku, resolved_item_name))

        po = PurchaseOrder(
            branch_id=data.branch_id,
            warehouse_id=warehouse.id,
            supplier_id=supplier.id,
            order_date=data.order_date or datetime.now(UTC).date(),
            expected_date=data.expected_date,
            status=PurchaseOrderStatus.PENDING,
            order_note=data.order_note,
            idempotency_key=idempotency_key,
            is_deleted=False,
        )
        self.db.add(po)
        self.db.flush()

        for resolved_ing_id, line, resolved_sku, resolved_item_name in resolved_lines:
            self.db.add(
                PurchaseOrderLine(
                    purchase_order_id=po.id,
                    ingredient_id=resolved_ing_id,
                    unit=line.unit,
                    ordered_qty=line.ordered_qty,
                    received_qty=Decimal("0.0000"),
                    unit_cost=line.unit_cost,
                    supplier_sku=resolved_sku,
                    supplier_item_name=resolved_item_name,
                )
            )
        self.db.commit()
        self.db.refresh(po)
        return self._serialize(po), True

    def receive(
        self,
        po_id: str,
        data: PurchaseOrderReceiveRequest,
        *,
        received_by: str,
    ) -> PurchaseOrderResponse:
        """Lock PENDING PO, record actual received counts via UC-021, and mark RECEIVED."""
        po = (
            self.db.query(PurchaseOrder)
            .filter(PurchaseOrder.id == po_id, PurchaseOrder.is_deleted.is_(False))
            .with_for_update()
            .first()
        )
        if po is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "PO_NOT_FOUND", "message": "Purchase order not found"},
            )
        if po.status != PurchaseOrderStatus.PENDING:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "PO_NOT_RECEIVABLE",
                    "message": f"Purchase order cannot be received in status {po.status}",
                },
            )
        supplier = self.db.query(Supplier).filter(Supplier.id == po.supplier_id).first()
        po_lines = (
            self.db.query(PurchaseOrderLine)
            .filter(PurchaseOrderLine.purchase_order_id == po.id)
            .all()
        )
        line_by_ing = {line.ingredient_id: line for line in po_lines}
        receipt_lines: list[StockReceiptLineInput] = []
        for received in data.lines:
            po_line = line_by_ing.get(received.ingredient_id)
            if po_line is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={
                        "code": "INGREDIENT_NOT_IN_PO",
                        "message": f"Ingredient '{received.ingredient_id}' not in purchase order",
                    },
                )
            po_line.received_qty = received.received_qty
            receipt_lines.append(
                StockReceiptLineInput(
                    ingredient_id=received.ingredient_id,
                    lot_no=received.lot_no,
                    expiry_date=received.expiry_date,
                    received_qty=received.received_qty,
                    unit=po_line.unit,
                    supplier_sku=po_line.supplier_sku,
                    supplier_item_name=po_line.supplier_item_name,
                )
            )

        receipt_req = StockReceiptCreateRequest(
            branch_id=po.branch_id,
            document_no=data.document_no,
            supplier_ref=supplier.name if supplier is not None else po.supplier_id,
            purchase_order_id=po.id,
            lines=receipt_lines,
        )
        self.receipt_service.apply_receipt_in_tx(
            receipt_req,
            warehouse_id=po.warehouse_id,
            received_by=received_by,
        )
        po.status = PurchaseOrderStatus.RECEIVED
        po.received_at = datetime.now(UTC)
        self.db.commit()
        self.db.refresh(po)
        return self._serialize(po)

    def cancel(self, po_id: str) -> PurchaseOrderResponse:
        """Cancel a PENDING purchase order without changing stock (UC-042 AF 4a)."""
        po = self.get_by_id(po_id)
        if po is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "PO_NOT_FOUND", "message": "Purchase order not found"},
            )
        if po.status != PurchaseOrderStatus.PENDING:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "PO_NOT_CANCELLABLE",
                    "message": f"Purchase order cannot be cancelled in status {po.status}",
                },
            )
        po.status = PurchaseOrderStatus.CANCELLED
        self.db.commit()
        self.db.refresh(po)
        return self._serialize(po)
