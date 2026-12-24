# pylint: disable=too-many-lines
"""StocktakeService implementing UC-023 snapshot, count, and two-stream end-of-day close."""

from datetime import UTC, date, datetime
from decimal import Decimal

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.models.event_outbox import EventOutbox
from app.models.hold_status import HoldStatus
from app.models.ingredient import Ingredient
from app.models.shrinkage_reset_audit_log import ShrinkageResetAuditLog
from app.models.stock import Stock
from app.models.stock_hold import StockHold
from app.models.stock_ledger import StockLedger
from app.models.stock_ledger_type import StockLedgerType
from app.models.stock_receipt import StockReceipt
from app.models.stock_receipt_line import StockReceiptLine
from app.models.stocktake import Stocktake
from app.models.stocktake_status import StocktakeStatus
from app.models.supplier import Supplier
from app.models.supplier_ingredient_sku import SupplierIngredientSku
from app.models.warehouse import Warehouse
from app.models.warehouse_type import WarehouseType
from app.models.waste_disposal import WasteDisposal
from app.schemas.stock.stocktake_close_request import StocktakeCloseRequest
from app.schemas.stock.stocktake_counts_request import StocktakeCountsRequest
from app.schemas.stock.stocktake_create_request import StocktakeCreateRequest
from app.services.recipe.recipe_service import convert_quantity
from app.services.warehouse.warehouse_service import WarehouseService


def _normalize_utc(dt: datetime) -> datetime:
    """Normalize naive/aware datetimes to timezone-aware UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _utc_date(dt: datetime) -> date:
    """Normalize naive/aware datetimes to a UTC calendar date."""
    return _normalize_utc(dt).date()


class StocktakeService:
    """Manages warehouse stocktakes and end-of-day physical reconciliation (UC-023)."""

    def __init__(self, db: Session) -> None:
        """Initialize StocktakeService with DB session."""
        self.db = db
        self.warehouse_service = WarehouseService(db)

    def get_by_id(self, stocktake_id: str) -> Stocktake | None:
        """Return a non-deleted stocktake session by UUID."""
        return (
            self.db.query(Stocktake)
            .filter(Stocktake.id == stocktake_id, Stocktake.is_deleted.is_(False))
            .first()
        )

    def list_stocktakes(
        self,
        branch_id: str | None = None,
        warehouse_type: WarehouseType | None = None,
    ) -> list[Stocktake]:
        """List stocktake history records optionally filtered by branch and warehouse type."""
        query = self.db.query(Stocktake).filter(
            Stocktake.is_deleted.is_(False),
            (Stocktake.status == StocktakeStatus.CLOSED) | (Stocktake.total_items > 0),
        )
        if branch_id:
            if warehouse_type:
                warehouse = (
                    self.db.query(Warehouse)
                    .filter(
                        Warehouse.branch_id == branch_id,
                        Warehouse.warehouse_type == warehouse_type,
                        Warehouse.is_active.is_(True),
                        Warehouse.is_deleted.is_(False),
                    )
                    .first()
                )
                if warehouse is None:
                    raise ValueError(
                        f"{warehouse_type.value} warehouse not found for branch '{branch_id}'"
                    )
            else:
                warehouse = self.warehouse_service.get_default_for_branch(branch_id)
            query = query.filter(Stocktake.warehouse_id == warehouse.id)
        return query.order_by(Stocktake.closed_at.desc()).all()

    def create_stocktake(self, data: StocktakeCreateRequest, *, counted_by: str) -> Stocktake:
        """Open a stocktake session and snapshot current book quantities and versions.

        If warehouse_type is provided, creates stocktake for that specific
        warehouse type (MAIN or KITCHEN). Otherwise, uses the default
        warehouse for the branch.
        """
        if data.warehouse_type:
            warehouse = (
                self.db.query(Warehouse)
                .filter(
                    Warehouse.branch_id == data.branch_id,
                    Warehouse.warehouse_type == data.warehouse_type,
                    Warehouse.is_active.is_(True),
                    Warehouse.is_deleted.is_(False),
                )
                .first()
            )
            if warehouse is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail={
                        "code": "WAREHOUSE_NOT_FOUND",
                        "message": f"{data.warehouse_type.value} warehouse not found for branch",
                    },
                )
        else:
            warehouse = self.warehouse_service.get_default_for_branch(data.branch_id)

        stocks = (
            self.db.query(Stock)
            .filter(
                Stock.warehouse_id == warehouse.id,
                Stock.is_deleted.is_(False),
            )
            .all()
        )
        if not stocks:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "STOCKTAKE_EMPTY_SNAPSHOT",
                    "message": "Cannot start a stocktake without stock items",
                },
            )
        snapshot: list[dict[str, object]] = [
            {
                "stock_id": s.id,
                "ingredient_id": s.ingredient_id,
                "book_quantity": str(s.quantity_on_hand),
                "reserved_quantity": str(s.reserved_quantity),
                "version": s.version,
            }
            for s in stocks
        ]
        session = Stocktake(
            warehouse_id=warehouse.id,
            counted_by=counted_by,
            counted_at=datetime.now(UTC),
            total_items=len(snapshot),
            discrepancy_count=0,
            summary=data.summary,
            snapshot_json=snapshot,
            counts_json=[],
            status=StocktakeStatus.OPEN,
            is_deleted=False,
        )
        self.db.add(session)
        self.db.commit()
        self.db.refresh(session)
        return session

    def record_counts(
        self,
        stocktake_id: str,
        data: StocktakeCountsRequest,
        *,
        counted_by: str | None = None,
    ) -> Stocktake:
        """Save physical counts and compute variances against snapshot book quantities."""
        session = self.get_by_id(stocktake_id)
        if session is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "code": "STOCKTAKE_NOT_FOUND",
                    "message": "Stocktake not found",
                },
            )
        if session.status != StocktakeStatus.OPEN:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "STOCKTAKE_CLOSED",
                    "message": "Stocktake is already closed",
                },
            )
        book_by_ing = {
            str(entry["ingredient_id"]): Decimal(str(entry["book_quantity"]))
            for entry in session.snapshot_json
        }
        recorded: list[dict[str, object]] = []
        discrepancies = 0
        for line in data.counts:
            book_qty = book_by_ing.get(line.ingredient_id, Decimal("0"))
            variance = line.counted_quantity - book_qty
            if variance != Decimal("0"):
                discrepancies += 1
            recorded.append(
                {
                    "ingredient_id": line.ingredient_id,
                    "book_quantity": str(book_qty),
                    "counted_quantity": str(line.counted_quantity),
                    "manual_loss_quantity": str(line.manual_loss_quantity),
                    "variance": str(variance),
                }
            )
        session.counts_json = recorded
        session.discrepancy_count = discrepancies
        if counted_by is not None:
            session.counted_by = counted_by
        self._update_shrinkage_metrics(session)
        self.db.commit()
        self.db.refresh(session)
        return session

    def _load_ingredient_metadata(
        self,
        ingredient_ids: list[str],
    ) -> tuple[dict[str, Ingredient], dict[str, list[dict[str, str]]]]:
        """Load ingredient catalog info and mapped supplier SKUs for stocktake lines."""
        if not ingredient_ids:
            return {}, {}
        ing_rows = self.db.query(Ingredient).filter(Ingredient.id.in_(ingredient_ids)).all()
        ing_by_id = {row.id: row for row in ing_rows}
        sku_rows = (
            self.db.query(SupplierIngredientSku, Supplier)
            .join(Supplier, SupplierIngredientSku.supplier_id == Supplier.id)
            .filter(
                SupplierIngredientSku.ingredient_id.in_(ingredient_ids),
                SupplierIngredientSku.is_deleted.is_(False),
                Supplier.is_deleted.is_(False),
            )
            .order_by(Supplier.name.asc(), SupplierIngredientSku.supplier_sku.asc())
            .all()
        )
        suppliers_by_ing: dict[str, list[dict[str, str]]] = {}
        for sku_row, supplier_row in sku_rows:
            suppliers_by_ing.setdefault(sku_row.ingredient_id, []).append(
                {
                    "supplier_id": supplier_row.id,
                    "supplier_name": supplier_row.name,
                    "supplier_sku": sku_row.supplier_sku,
                    "supplier_item_name": sku_row.supplier_item_name or "",
                }
            )
        return ing_by_id, suppliers_by_ing

    def _update_shrinkage_metrics(self, session: Stocktake) -> None:
        """Compute monetary shrinkage variance in VND and enrich count rows."""
        ing_ids = [str(line["ingredient_id"]) for line in session.counts_json]
        ing_by_id, suppliers_by_ing = self._load_ingredient_metadata(ing_ids)
        total_value = Decimal("0.00")
        enriched: list[dict[str, object]] = []
        for line in session.counts_json:
            ing_id = str(line["ingredient_id"])
            ing = ing_by_id.get(ing_id)
            variance = Decimal(str(line.get("variance", "0")))
            manual_loss = Decimal(str(line.get("manual_loss_quantity", "0")))
            loss_qty = max(Decimal("0"), -variance, manual_loss)
            unit_cost = ing.unit_cost if ing is not None else Decimal("0")
            line_loss_value = (loss_qty * unit_cost).quantize(Decimal("0.01"))
            total_value += line_loss_value
            enriched.append(
                {
                    **line,
                    "ingredient_sku": (ing.sku if ing is not None else None)
                    or line.get("ingredient_sku"),
                    "ingredient_name": (ing.name if ing is not None else None)
                    or line.get("ingredient_name")
                    or "",
                    "unit": (ing.unit if ing is not None else None) or line.get("unit") or "",
                    "unit_cost": str(unit_cost),
                    "loss_quantity": str(loss_qty),
                    "loss_value": str(line_loss_value),
                    "suppliers": suppliers_by_ing.get(ing_id, []),
                }
            )
        session.counts_json = enriched
        session.shrinkage_value = total_value.quantize(Decimal("0.01"))
        session.shrinkage_alert_triggered = (
            session.shrinkage_value >= session.shrinkage_alert_threshold
        )

    def _branch_warehouse_ids(self, warehouse_id: str) -> list[str]:
        """Return all non-deleted warehouse IDs in the same branch as warehouse_id."""
        warehouse = self.db.query(Warehouse).filter(Warehouse.id == warehouse_id).first()
        if warehouse is None:
            return [warehouse_id]
        rows = (
            self.db.query(Warehouse.id)
            .filter(
                Warehouse.branch_id == warehouse.branch_id,
                Warehouse.is_deleted.is_(False),
            )
            .all()
        )
        return [row[0] for row in rows] or [warehouse_id]

    def pull_receipts(self, stocktake_id: str) -> Stocktake:
        """Aggregate same-day inbound StockReceipts / PO deliveries across the branch."""
        session = self.get_by_id(stocktake_id)
        if session is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "STOCKTAKE_NOT_FOUND", "message": "Stocktake not found"},
            )
        target_day = _utc_date(session.counted_at)
        wh_ids = self._branch_warehouse_ids(session.warehouse_id)
        receipts = (
            self.db.query(StockReceipt)
            .filter(
                StockReceipt.warehouse_id.in_(wh_ids),
                StockReceipt.is_deleted.is_(False),
            )
            .all()
        )
        today_receipt_ids = [r.id for r in receipts if _utc_date(r.received_at) == target_day]
        totals: dict[str, Decimal] = {}
        units: dict[str, str] = {}
        if today_receipt_ids:
            lines = (
                self.db.query(StockReceiptLine)
                .filter(
                    StockReceiptLine.receipt_id.in_(today_receipt_ids),
                    StockReceiptLine.is_deleted.is_(False),
                )
                .all()
            )
            ings = {
                i.id: i
                for i in self.db.query(Ingredient)
                .filter(Ingredient.id.in_({line.ingredient_id for line in lines}))
                .all()
            }
            for line in lines:
                ing = ings.get(line.ingredient_id)
                target_unit = ing.unit if ing is not None else line.unit
                qty = (
                    convert_quantity(line.received_qty, line.unit, target_unit)
                    if ing is not None
                    else line.received_qty
                )
                totals[line.ingredient_id] = totals.get(line.ingredient_id, Decimal("0")) + qty
                units[line.ingredient_id] = target_unit
        session.pulled_receipts_json = [
            {
                "ingredient_id": ing_id,
                "receipt_qty": str(qty),
                "unit": units.get(ing_id, ""),
            }
            for ing_id, qty in sorted(totals.items())
        ]
        self.db.commit()
        self.db.refresh(session)
        return session

    def pull_exports(self, stocktake_id: str) -> Stocktake:
        """Aggregate same-day BOM consumed holds + waste disposals across the branch."""
        session = self.get_by_id(stocktake_id)
        if session is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "STOCKTAKE_NOT_FOUND", "message": "Stocktake not found"},
            )
        target_day = _utc_date(session.counted_at)
        wh_ids = self._branch_warehouse_ids(session.warehouse_id)
        bom_totals: dict[str, Decimal] = {}
        holds = (
            self.db.query(StockHold)
            .filter(
                StockHold.warehouse_id.in_(wh_ids),
                StockHold.status == HoldStatus.CONSUMED,
                StockHold.is_deleted.is_(False),
            )
            .all()
        )
        for hold in holds:
            stamp = hold.consumed_at or hold.created_at
            if _utc_date(stamp) == target_day:
                bom_totals[hold.ingredient_id] = (
                    bom_totals.get(hold.ingredient_id, Decimal("0")) + hold.quantity
                )
        waste_totals: dict[str, Decimal] = {}
        disposals = (
            self.db.query(WasteDisposal).filter(WasteDisposal.warehouse_id.in_(wh_ids)).all()
        )
        for waste in disposals:
            if _utc_date(waste.created_at) == target_day:
                waste_totals[waste.ingredient_id] = (
                    waste_totals.get(waste.ingredient_id, Decimal("0")) + waste.quantity
                )
        all_ings = sorted(set(bom_totals) | set(waste_totals))
        ing_units: dict[str, str] = {}
        if all_ings:
            ing_units = {
                row.id: row.unit
                for row in self.db.query(Ingredient).filter(Ingredient.id.in_(all_ings)).all()
            }
        session.pulled_exports_json = [
            {
                "ingredient_id": ing_id,
                "bom_consumed_qty": str(bom_totals.get(ing_id, Decimal("0"))),
                "waste_qty": str(waste_totals.get(ing_id, Decimal("0"))),
                "total_export_qty": str(
                    bom_totals.get(ing_id, Decimal("0")) + waste_totals.get(ing_id, Decimal("0"))
                ),
                "unit": ing_units.get(ing_id, ""),
            }
            for ing_id in all_ings
        ]
        self.db.commit()
        self.db.refresh(session)
        return session

    def _branch_all_warehouse_ids(self, branch_id: str) -> list[str]:
        """Return all active warehouse IDs (MAIN and ZONE) for a branch."""
        rows = (
            self.db.query(Warehouse.id)
            .filter(Warehouse.branch_id == branch_id, Warehouse.is_deleted.is_(False))
            .all()
        )
        return [row[0] for row in rows]

    def _find_month_resets(
        self,
        wh_ids: list[str],
        now: datetime,
    ) -> list[ShrinkageResetAuditLog]:
        """Return all shrinkage reset audit entries in the current UTC calendar month."""
        if not wh_ids:
            return []
        audits = (
            self.db.query(ShrinkageResetAuditLog)
            .filter(ShrinkageResetAuditLog.warehouse_id.in_(wh_ids))
            .order_by(ShrinkageResetAuditLog.reset_at.desc())
            .all()
        )
        return [
            entry
            for entry in audits
            if _normalize_utc(entry.reset_at).year == now.year
            and _normalize_utc(entry.reset_at).month == now.month
        ]

    def get_monthly_shrinkage_summary(self, branch_id: str) -> dict[str, object]:
        """Aggregate monthly waste + stocktake shortage VND against ceiling threshold."""
        now = datetime.now(UTC)
        month_start = datetime(now.year, now.month, 1, tzinfo=UTC)
        wh_ids = self._branch_all_warehouse_ids(branch_id)
        if not wh_ids:
            return {
                "branch_id": branch_id,
                "month_key": f"{now.year:04d}-{now.month:02d}",
                "waste_loss_value": Decimal("0.00"),
                "stocktake_loss_value": Decimal("0.00"),
                "total_shrinkage_value": Decimal("0.00"),
                "ceiling_threshold": Decimal("50000000.00"),
                "usage_percent": Decimal("0.00"),
                "is_over_ceiling": False,
                "can_reset_this_month": True,
                "last_reset_at": None,
                "last_reset_by": None,
                "last_reset_reason": None,
                "audits": [],
            }

        all_audits = (
            self.db.query(ShrinkageResetAuditLog)
            .filter(ShrinkageResetAuditLog.warehouse_id.in_(wh_ids))
            .order_by(ShrinkageResetAuditLog.reset_at.desc())
            .all()
        )
        month_resets = [
            entry
            for entry in all_audits
            if _normalize_utc(entry.reset_at).year == now.year
            and _normalize_utc(entry.reset_at).month == now.month
        ]
        last_reset = month_resets[0] if month_resets else None
        window_start = _normalize_utc(last_reset.reset_at) if last_reset else month_start

        waste_rows = (
            self.db.query(WasteDisposal).filter(WasteDisposal.warehouse_id.in_(wh_ids)).all()
        )
        waste_loss = Decimal("0.00")
        missing_cost_ing_ids = {
            w.ingredient_id for w in waste_rows if (w.loss_value or Decimal("0")) == Decimal("0")
        }
        ing_costs: dict[str, Decimal] = {}
        if missing_cost_ing_ids:
            ing_costs = {
                row.id: row.unit_cost
                for row in self.db.query(Ingredient)
                .filter(Ingredient.id.in_(list(missing_cost_ing_ids)))
                .all()
            }
        for w in waste_rows:
            created = _normalize_utc(w.created_at)
            in_window = created > window_start if last_reset else created >= month_start
            if not in_window:
                continue
            row_val = (
                w.loss_value
                if w.loss_value and w.loss_value > 0
                else (w.quantity * ing_costs.get(w.ingredient_id, Decimal("0")))
            )
            waste_loss += Decimal(row_val)

        stocktake_rows = (
            self.db.query(Stocktake)
            .filter(
                Stocktake.warehouse_id.in_(wh_ids),
                Stocktake.is_deleted.is_(False),
            )
            .order_by(Stocktake.counted_at.desc())
            .all()
        )
        stocktake_loss = Decimal("0.00")
        ceiling = Decimal("50000000.00")
        if stocktake_rows:
            ceiling = stocktake_rows[0].shrinkage_alert_threshold or Decimal("50000000.00")
        for st in stocktake_rows:
            counted = _normalize_utc(st.counted_at)
            in_window = counted > window_start if last_reset else counted >= month_start
            if not in_window:
                continue
            stocktake_loss += st.shrinkage_value or Decimal("0.00")

        waste_loss = waste_loss.quantize(Decimal("0.01"))
        stocktake_loss = stocktake_loss.quantize(Decimal("0.01"))
        total_val = (waste_loss + stocktake_loss).quantize(Decimal("0.01"))
        usage_pct = (
            min(Decimal("100.00"), (total_val / ceiling * Decimal("100")).quantize(Decimal("0.01")))
            if ceiling > Decimal("0")
            else Decimal("0.00")
        )
        return {
            "branch_id": branch_id,
            "month_key": f"{now.year:04d}-{now.month:02d}",
            "waste_loss_value": waste_loss,
            "stocktake_loss_value": stocktake_loss,
            "total_shrinkage_value": total_val,
            "ceiling_threshold": ceiling,
            "usage_percent": usage_pct,
            "is_over_ceiling": total_val >= ceiling,
            "can_reset_this_month": last_reset is None,
            "last_reset_at": last_reset.reset_at if last_reset else None,
            "last_reset_by": last_reset.reset_by if last_reset else None,
            "last_reset_reason": last_reset.reason if last_reset else None,
            "audits": all_audits,
        }

    def reset_monthly_shrinkage(
        self,
        branch_id: str,
        reason: str,
        *,
        actor_id: str,
    ) -> dict[str, object]:
        """Reset branch monthly shrinkage meter once per calendar month with audit log."""
        now = datetime.now(UTC)
        wh_ids = self._branch_all_warehouse_ids(branch_id)
        if not wh_ids:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "WAREHOUSE_NOT_FOUND", "message": "Branch warehouse not found"},
            )
        if self._find_month_resets(wh_ids, now):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "SHRINKAGE_MONTHLY_RESET_LIMIT_REACHED",
                    "message": "Chỉ được reset khấu hao 1 lần mỗi tháng.",
                },
            )
        summary_before = self.get_monthly_shrinkage_summary(branch_id)
        total_before = Decimal(str(summary_before["total_shrinkage_value"]))
        default_wh = self.warehouse_service.get_default_for_branch(branch_id)
        month_start = datetime(now.year, now.month, 1, tzinfo=UTC)
        month_stocktakes = (
            self.db.query(Stocktake)
            .filter(
                Stocktake.warehouse_id.in_(wh_ids),
                Stocktake.is_deleted.is_(False),
            )
            .order_by(Stocktake.counted_at.desc())
            .all()
        )
        latest_st = month_stocktakes[0] if month_stocktakes else None
        for st in month_stocktakes:
            if _normalize_utc(st.counted_at) >= month_start:
                st.shrinkage_value = Decimal("0.00")
                st.shrinkage_alert_triggered = False
        audit = ShrinkageResetAuditLog(
            stocktake_id=latest_st.id if latest_st is not None else None,
            warehouse_id=default_wh.id,
            previous_shrinkage_value=total_before,
            reason=reason.strip(),
            reset_by=actor_id,
            reset_at=now,
        )
        self.db.add(audit)
        self.db.commit()
        return self.get_monthly_shrinkage_summary(branch_id)

    def reset_shrinkage(
        self,
        stocktake_id: str,
        reason: str,
        *,
        actor_id: str,
    ) -> Stocktake:
        """Reset computed stocktake shrinkage to 0 (max once per calendar month per branch)."""
        session = self.get_by_id(stocktake_id)
        if session is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "STOCKTAKE_NOT_FOUND", "message": "Stocktake not found"},
            )
        now = datetime.now(UTC)
        warehouse = self.warehouse_service.get_by_id(session.warehouse_id)
        wh_ids = (
            self._branch_all_warehouse_ids(warehouse.branch_id)
            if warehouse is not None
            else [session.warehouse_id]
        )
        if self._find_month_resets(wh_ids, now):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "SHRINKAGE_MONTHLY_RESET_LIMIT_REACHED",
                    "message": "Chỉ được reset khấu hao 1 lần mỗi tháng.",
                },
            )
        audit = ShrinkageResetAuditLog(
            stocktake_id=session.id,
            warehouse_id=session.warehouse_id,
            previous_shrinkage_value=session.shrinkage_value,
            reason=reason.strip(),
            reset_by=actor_id,
            reset_at=now,
        )
        session.shrinkage_value = Decimal("0.00")
        session.shrinkage_alert_triggered = False
        self.db.add(audit)
        self.db.commit()
        self.db.refresh(session)
        return session

    def list_shrinkage_audits(self, stocktake_id: str) -> list[ShrinkageResetAuditLog]:
        """List shrinkage reset audit history entries for a stocktake."""
        session = self.get_by_id(stocktake_id)
        if session is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "STOCKTAKE_NOT_FOUND", "message": "Stocktake not found"},
            )
        return (
            self.db.query(ShrinkageResetAuditLog)
            .filter(ShrinkageResetAuditLog.stocktake_id == stocktake_id)
            .order_by(ShrinkageResetAuditLog.reset_at.desc())
            .all()
        )

    def _reconcile_consumed_holds(self, session: Stocktake, *, closed_by: str) -> int:
        """Clear reserved qty for CONSUMED BOM holds (physical already deducted at consume time)."""
        consumed_holds = (
            self.db.query(StockHold)
            .filter(
                StockHold.warehouse_id == session.warehouse_id,
                StockHold.status == HoldStatus.CONSUMED,
                StockHold.is_deleted.is_(False),
            )
            .all()
        )
        totals: dict[str, Decimal] = {}
        for hold in consumed_holds:
            totals[hold.stock_id] = totals.get(hold.stock_id, Decimal("0")) + hold.quantity

        for stock_id, total_qty in totals.items():
            stock = self.db.query(Stock).filter(Stock.id == stock_id).first()
            if stock is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "code": "STOCK_NOT_FOUND",
                        "message": "Stock record not found for consumed hold",
                    },
                )
            # Physical stock (quantity_on_hand) was already deducted when hold was consumed.
            # Here we only clear any remaining reserved_quantity and create ledger entry.
            before = stock.quantity_on_hand
            stock.reserved_quantity = max(Decimal("0"), stock.reserved_quantity - total_qty)
            stock.version += 1

            # Find supplier_sku and supplier_item_name from latest INBOUND ledger entry
            source_ledger = (
                self.db.query(StockLedger)
                .filter(
                    StockLedger.warehouse_id == stock.warehouse_id,
                    StockLedger.ingredient_id == stock.ingredient_id,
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
                    warehouse_id=stock.warehouse_id,
                    ingredient_id=stock.ingredient_id,
                    change_type=StockLedgerType.CONSUME_CONFIRM,
                    quantity_change=-total_qty,
                    balance_before=before,
                    balance_after=stock.quantity_on_hand,
                    reference_type="STOCKTAKE_CLOSE",
                    reference_id=session.id,
                    actor_id=closed_by,
                    reason="End-of-day BOM consumed hold settlement",
                    supplier_sku=supplier_sku,
                    supplier_item_name=supplier_item_name,
                    is_deleted=False,
                )
            )
        for hold in consumed_holds:
            hold.is_deleted = True
        return len(consumed_holds)

    def _apply_manual_losses(self, session: Stocktake, *, closed_by: str) -> None:
        """Deduct indirect manual losses recorded during stocktake counting."""
        for line in session.counts_json:
            loss_qty = Decimal(str(line.get("manual_loss_quantity", "0")))
            if loss_qty <= Decimal("0"):
                continue
            ing_id = str(line["ingredient_id"])
            stock = (
                self.db.query(Stock)
                .filter(
                    Stock.warehouse_id == session.warehouse_id,
                    Stock.ingredient_id == ing_id,
                    Stock.is_deleted.is_(False),
                )
                .first()
            )
            if stock is None or (stock.quantity_on_hand - stock.reserved_quantity) < loss_qty:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "code": "INSUFFICIENT_AVAILABLE_FOR_LOSS",
                        "message": "Manual loss exceeds available stock",
                    },
                )
            before = stock.quantity_on_hand
            stock.quantity_on_hand = before - loss_qty
            stock.version += 1

            # Find supplier_sku and supplier_item_name from latest INBOUND ledger entry
            source_ledger = (
                self.db.query(StockLedger)
                .filter(
                    StockLedger.warehouse_id == stock.warehouse_id,
                    StockLedger.ingredient_id == ing_id,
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
                    warehouse_id=stock.warehouse_id,
                    ingredient_id=ing_id,
                    change_type=StockLedgerType.MANUAL_LOSS,
                    quantity_change=-loss_qty,
                    balance_before=before,
                    balance_after=stock.quantity_on_hand,
                    reference_type="STOCKTAKE_CLOSE",
                    reference_id=session.id,
                    actor_id=closed_by,
                    reason="End-of-day indirect ingredient manual loss",
                    supplier_sku=supplier_sku,
                    supplier_item_name=supplier_item_name,
                    is_deleted=False,
                )
            )

    def close_stocktake(
        self,
        stocktake_id: str,
        data: StocktakeCloseRequest,
        *,
        closed_by: str,
    ) -> Stocktake:
        """Close stocktake, settle consumed BOM holds & manual losses, emit StockReconciled."""
        session = self.get_by_id(stocktake_id)
        if session is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "code": "STOCKTAKE_NOT_FOUND",
                    "message": "Stocktake not found",
                },
            )
        if session.status != StocktakeStatus.OPEN:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "STOCKTAKE_CLOSED",
                    "message": "Stocktake is already closed",
                },
            )
        settled_holds = self._reconcile_consumed_holds(session, closed_by=closed_by)
        self._apply_manual_losses(session, closed_by=closed_by)
        self._update_shrinkage_metrics(session)

        session.status = StocktakeStatus.CLOSED
        session.closed_by = closed_by
        session.closed_at = datetime.now(UTC)
        if data.summary is not None:
            session.summary = data.summary
        self.db.add(
            EventOutbox(
                aggregate_type="Stocktake",
                aggregate_id=session.id,
                event_type="StockReconciled",
                producer="inventory-service",
                payload={
                    "stocktake_id": session.id,
                    "warehouse_id": session.warehouse_id,
                    "settled_holds": settled_holds,
                    "discrepancy_count": session.discrepancy_count,
                },
            )
        )
        self.db.commit()
        self.db.refresh(session)
        return session
