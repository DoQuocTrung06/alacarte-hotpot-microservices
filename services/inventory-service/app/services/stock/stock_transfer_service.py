"""StockTransferService for managing stock transfers between MAIN and KITCHEN warehouses."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import uuid4

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

if TYPE_CHECKING:
    from app.models.daily_stock_availability import DailyStockAvailability

from app.models.stock import Stock
from app.models.stock_ledger import StockLedger
from app.models.stock_ledger_type import StockLedgerType
from app.models.stock_transfer import StockTransfer
from app.models.stock_transfer_line import StockTransferLine
from app.models.stock_transfer_status import StockTransferStatus
from app.models.warehouse import Warehouse
from app.models.warehouse_type import WarehouseType
from app.schemas.stock.stock_transfer_create_request import StockTransferCreateRequest
from app.schemas.stock.stock_transfer_response import (
    StockTransferLineResponse,
    StockTransferResponse,
)
from app.services.availability.availability_service import AvailabilityService


class StockTransferService:
    """Service for creating and completing stock transfers."""

    def __init__(self, session: Session) -> None:
        """Initialize StockTransferService."""
        self.session = session

    def create_transfer(
        self, request: StockTransferCreateRequest, user_id: str
    ) -> StockTransferResponse:
        """Create a new stock transfer in DRAFT status."""
        # Validate source is MAIN, dest is KITCHEN, same branch
        source = self.session.get(Warehouse, request.source_warehouse_id)
        dest = self.session.get(Warehouse, request.dest_warehouse_id)

        if not source or not dest:
            raise ValueError("Source or destination warehouse not found")

        if source.warehouse_type != WarehouseType.MAIN:
            raise ValueError("Source warehouse must be MAIN type")

        if dest.warehouse_type != WarehouseType.ZONE:
            raise ValueError("Destination warehouse must be ZONE type")

        if source.branch_id != dest.branch_id:
            raise ValueError("Source and destination must be in the same branch")

        # Check for duplicate document_no
        existing = self.session.execute(
            select(StockTransfer).where(StockTransfer.document_no == request.document_no)
        ).scalar_one_or_none()
        if existing:
            raise ValueError(f"Document number {request.document_no} already exists")

        # Create transfer header
        transfer = StockTransfer(
            id=str(uuid4()),
            document_no=request.document_no,
            source_warehouse_id=request.source_warehouse_id,
            dest_warehouse_id=request.dest_warehouse_id,
            status=StockTransferStatus.DRAFT,
            requested_by=user_id,
            requested_at=datetime.now(UTC),
            notes=request.notes,
        )
        self.session.add(transfer)
        self.session.flush()

        # Create transfer lines
        for line_req in request.lines:
            line = StockTransferLine(
                id=str(uuid4()),
                transfer_id=transfer.id,
                ingredient_id=line_req.ingredient_id,
                lot_no=line_req.lot_no,
                expiry_date=line_req.expiry_date,
                requested_qty=line_req.requested_qty,
                shipped_qty=Decimal("0"),
                received_qty=Decimal("0"),
                unit=line_req.unit,
                status=StockTransferStatus.DRAFT,
            )
            self.session.add(line)

        self.session.commit()
        self.session.refresh(transfer)
        return self._to_response(transfer)

    def _require_transfer(
        self, transfer_id: str, expected_status: StockTransferStatus
    ) -> StockTransfer:
        """Fetch transfer and assert expected workflow status."""
        transfer = self.session.get(StockTransfer, transfer_id)
        if not transfer or transfer.is_deleted:
            raise ValueError("Transfer not found")
        if transfer.status != expected_status:
            raise ValueError(
                f"Transfer must be in {expected_status.value} status, current: {transfer.status}"
            )
        return transfer

    def _validate_source_stock(self, transfer: StockTransfer) -> None:
        """Ensure every transfer line has sufficient available stock at source warehouse."""
        for line in transfer.lines:
            stock = self.session.execute(
                select(Stock).where(
                    and_(
                        Stock.warehouse_id == transfer.source_warehouse_id,
                        Stock.ingredient_id == line.ingredient_id,
                        Stock.is_deleted.is_(False),
                    )
                )
            ).scalar_one_or_none()
            available = stock.quantity_on_hand - stock.reserved_quantity if stock else Decimal("0")
            if not stock or available < line.requested_qty:
                raise ValueError(
                    f"Insufficient stock for ingredient {line.ingredient_id} "
                    f"at source warehouse. Available: {available}, "
                    f"Requested: {line.requested_qty}"
                )

    def _find_supplier_lineage(
        self,
        warehouse_id: str,
        ingredient_id: str,
        *,
        transfer_id: str | None = None,
    ) -> tuple[str | None, str | None]:
        """Resolve supplier SKU lineage from transfer-out or latest source inbound ledger."""
        if transfer_id is not None:
            out_ledger = (
                self.session.execute(
                    select(StockLedger)
                    .where(
                        and_(
                            StockLedger.reference_type == "STOCK_TRANSFER",
                            StockLedger.reference_id == transfer_id,
                            StockLedger.ingredient_id == ingredient_id,
                            StockLedger.change_type == StockLedgerType.TRANSFER_OUT,
                            StockLedger.is_deleted.is_(False),
                        )
                    )
                    .order_by(StockLedger.created_at.desc())
                    .limit(1)
                )
                .scalars()
                .first()
            )
            if out_ledger is not None and (
                out_ledger.supplier_sku is not None or out_ledger.supplier_item_name is not None
            ):
                return out_ledger.supplier_sku, out_ledger.supplier_item_name

        source_ledger = (
            self.session.execute(
                select(StockLedger)
                .where(
                    and_(
                        StockLedger.warehouse_id == warehouse_id,
                        StockLedger.ingredient_id == ingredient_id,
                        StockLedger.change_type == StockLedgerType.INBOUND,
                        StockLedger.is_deleted.is_(False),
                    )
                )
                .order_by(StockLedger.created_at.desc())
                .limit(1)
            )
            .scalars()
            .first()
        )
        if source_ledger is None:
            return None, None
        return source_ledger.supplier_sku, source_ledger.supplier_item_name

    def _ship_line(
        self,
        transfer: StockTransfer,
        line: StockTransferLine,
        actor_id: str,
    ) -> tuple[str | None, str | None]:
        """Deduct source MAIN stock and write TRANSFER_OUT ledger preserving supplier SKU."""
        source_stock = self.session.execute(
            select(Stock).where(
                and_(
                    Stock.warehouse_id == transfer.source_warehouse_id,
                    Stock.ingredient_id == line.ingredient_id,
                    Stock.is_deleted.is_(False),
                )
            )
        ).scalar_one_or_none()
        if not source_stock:
            raise ValueError(
                f"Source stock not found for ingredient {line.ingredient_id} "
                f"in warehouse {transfer.source_warehouse_id}"
            )
        before = source_stock.quantity_on_hand
        source_stock.quantity_on_hand = before - line.requested_qty
        source_stock.version += 1

        supplier_sku, supplier_item_name = self._find_supplier_lineage(
            transfer.source_warehouse_id, line.ingredient_id
        )
        self.session.add(
            StockLedger(
                stock_id=source_stock.id,
                warehouse_id=transfer.source_warehouse_id,
                ingredient_id=line.ingredient_id,
                change_type=StockLedgerType.TRANSFER_OUT,
                quantity_change=-line.requested_qty,
                balance_before=before,
                balance_after=source_stock.quantity_on_hand,
                reference_type="STOCK_TRANSFER",
                reference_id=transfer.id,
                actor_id=actor_id,
                reason=f"Transfer out {transfer.document_no} line {line.id}",
                supplier_sku=supplier_sku,
                supplier_item_name=supplier_item_name,
                is_deleted=False,
            )
        )
        return supplier_sku, supplier_item_name

    def _receive_line(
        self,
        transfer: StockTransfer,
        line: StockTransferLine,
        actor_id: str,
        qty: Decimal,
        *,
        supplier_lineage: tuple[str | None, str | None] | None = None,
    ) -> None:
        """Credit destination ZONE stock and write TRANSFER_IN ledger."""
        dest_stock = self.session.execute(
            select(Stock).where(
                and_(
                    Stock.warehouse_id == transfer.dest_warehouse_id,
                    Stock.ingredient_id == line.ingredient_id,
                    Stock.is_deleted.is_(False),
                )
            )
        ).scalar_one_or_none()

        if dest_stock:
            before = dest_stock.quantity_on_hand
            dest_stock.quantity_on_hand = before + qty
            dest_stock.version += 1
            if dest_stock.primary_expiry_date is None and line.expiry_date is not None:
                dest_stock.primary_expiry_date = line.expiry_date
        else:
            dest_stock = Stock(
                warehouse_id=transfer.dest_warehouse_id,
                ingredient_id=line.ingredient_id,
                quantity_on_hand=qty,
                reserved_quantity=Decimal("0.0000"),
                primary_expiry_date=line.expiry_date,
                version=1,
                is_deleted=False,
            )
            self.session.add(dest_stock)
            self.session.flush()
            before = Decimal("0.0000")

        supplier_sku, supplier_item_name = (
            supplier_lineage
            if supplier_lineage is not None
            else self._find_supplier_lineage(
                transfer.source_warehouse_id,
                line.ingredient_id,
                transfer_id=transfer.id,
            )
        )
        self.session.add(
            StockLedger(
                stock_id=dest_stock.id,
                warehouse_id=transfer.dest_warehouse_id,
                ingredient_id=line.ingredient_id,
                change_type=StockLedgerType.TRANSFER_IN,
                quantity_change=qty,
                balance_before=before,
                balance_after=dest_stock.quantity_on_hand,
                reference_type="STOCK_TRANSFER",
                reference_id=transfer.id,
                actor_id=actor_id,
                reason=f"Transfer in {transfer.document_no} line {line.id}",
                supplier_sku=supplier_sku,
                supplier_item_name=supplier_item_name,
                is_deleted=False,
            )
        )

    def ship_transfer(self, transfer_id: str, shipped_by: str) -> StockTransferResponse:
        """Manager confirms picking from MAIN warehouse (DRAFT -> IN_TRANSIT)."""
        transfer = self._require_transfer(transfer_id, StockTransferStatus.DRAFT)
        self._validate_source_stock(transfer)

        now = datetime.now(UTC)
        transfer.status = StockTransferStatus.IN_TRANSIT
        transfer.shipped_by = shipped_by
        transfer.shipped_at = now

        for line in transfer.lines:
            line.status = StockTransferStatus.IN_TRANSIT
            line.shipped_qty = line.requested_qty
            self._ship_line(transfer, line, shipped_by)

        self.session.commit()
        self.session.refresh(transfer)
        response = self._to_response(transfer)

        dest_warehouse = self.session.get(Warehouse, transfer.dest_warehouse_id)
        if dest_warehouse is not None:
            AvailabilityService(self.session).refresh_branch(dest_warehouse.branch_id)
        return response

    def receive_transfer(
        self, transfer_id: str, received_by: str
    ) -> tuple[StockTransferResponse, list["DailyStockAvailability"]]:
        """Confirm receipt at ZONE warehouse (IN_TRANSIT -> RECEIVED) and refresh availability."""
        transfer = self._require_transfer(transfer_id, StockTransferStatus.IN_TRANSIT)
        dest_warehouse = self.session.get(Warehouse, transfer.dest_warehouse_id)
        if not dest_warehouse:
            raise ValueError("Destination warehouse not found")

        now = datetime.now(UTC)
        transfer.status = StockTransferStatus.RECEIVED
        transfer.received_by = received_by
        transfer.received_at = now

        for line in transfer.lines:
            qty = line.shipped_qty if line.shipped_qty > Decimal("0") else line.requested_qty
            line.status = StockTransferStatus.RECEIVED
            line.received_qty = qty
            self._receive_line(transfer, line, received_by, qty)

        self.session.commit()
        self.session.refresh(transfer)
        response = self._to_response(transfer)
        updated_rows, _ = AvailabilityService(self.session).refresh_branch(dest_warehouse.branch_id)
        return response, updated_rows

    def complete_transfer(self, transfer_id: str, user_id: str) -> StockTransferResponse:
        """Atomically complete a stock transfer.

        Ship from source, receive at dest, create ledger entries.
        """
        transfer = self._require_transfer(transfer_id, StockTransferStatus.DRAFT)
        self._validate_source_stock(transfer)

        now = datetime.now(UTC)
        transfer.status = StockTransferStatus.RECEIVED
        transfer.shipped_by = user_id
        transfer.shipped_at = now
        transfer.received_by = user_id
        transfer.received_at = now

        for line in transfer.lines:
            line.status = StockTransferStatus.RECEIVED
            line.shipped_qty = line.requested_qty
            line.received_qty = line.requested_qty
            lineage = self._ship_line(transfer, line, user_id)
            self._receive_line(
                transfer, line, user_id, line.requested_qty, supplier_lineage=lineage
            )

        self.session.commit()
        self.session.refresh(transfer)
        response = self._to_response(transfer)

        dest_warehouse = self.session.get(Warehouse, transfer.dest_warehouse_id)
        if dest_warehouse is not None:
            AvailabilityService(self.session).refresh_branch(dest_warehouse.branch_id)
        return response

    def get_transfer(self, transfer_id: str) -> StockTransferResponse | None:
        """Get a stock transfer by ID."""
        transfer = self.session.get(StockTransfer, transfer_id)
        if not transfer:
            return None
        return self._to_response(transfer)

    def list_transfers(
        self,
        branch_id: str | None = None,
        status: StockTransferStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[StockTransferResponse]:
        """List stock transfers with optional filters."""
        query = select(StockTransfer).where(StockTransfer.is_deleted.is_(False))

        if branch_id:
            # Join with source warehouse to filter by branch
            query = query.join(Warehouse, StockTransfer.source_warehouse_id == Warehouse.id).where(
                Warehouse.branch_id == branch_id
            )

        if status:
            query = query.where(StockTransfer.status == status)

        query = query.order_by(StockTransfer.requested_at.desc()).limit(limit).offset(offset)
        transfers = self.session.execute(query).scalars().all()
        return [self._to_response(t) for t in transfers]

    def _to_response(self, transfer: StockTransfer) -> StockTransferResponse:
        """Convert StockTransfer to response DTO."""
        lines = [
            StockTransferLineResponse(
                id=line.id,
                transfer_id=line.transfer_id,
                ingredient_id=line.ingredient_id,
                lot_no=line.lot_no,
                expiry_date=line.expiry_date,
                requested_qty=line.requested_qty,
                shipped_qty=line.shipped_qty,
                received_qty=line.received_qty,
                unit=line.unit,
                status=line.status,
                is_deleted=line.is_deleted,
            )
            for line in transfer.lines
        ]
        return StockTransferResponse(
            id=transfer.id,
            document_no=transfer.document_no,
            source_warehouse_id=transfer.source_warehouse_id,
            dest_warehouse_id=transfer.dest_warehouse_id,
            status=transfer.status,
            requested_by=transfer.requested_by,
            requested_at=transfer.requested_at,
            shipped_by=transfer.shipped_by,
            shipped_at=transfer.shipped_at,
            received_by=transfer.received_by,
            received_at=transfer.received_at,
            notes=transfer.notes,
            is_deleted=transfer.is_deleted,
            lines=lines,
        )
