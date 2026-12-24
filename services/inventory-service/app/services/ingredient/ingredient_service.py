"""IngredientService implementing UC-018 ingredient CRUD and UC-037 price audit."""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

from fastapi import HTTPException, status
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.models.ingredient import Ingredient
from app.models.ingredient_price_history import IngredientPriceHistory
from app.models.stock import Stock
from app.models.stock_ledger import StockLedger
from app.models.stock_ledger_type import StockLedgerType
from app.schemas.ingredient.ingredient_create_request import IngredientCreateRequest
from app.schemas.ingredient.ingredient_price_entry_response import (
    IngredientPriceEntryResponse,
)
from app.schemas.ingredient.ingredient_price_history_response import (
    IngredientPriceHistoryResponse,
)
from app.schemas.ingredient.ingredient_update_request import IngredientUpdateRequest
from app.services.warehouse.warehouse_service import WarehouseService


class IngredientService:
    """Manages catalog ingredients, default-warehouse opening stock, and unit-cost history."""

    def __init__(self, db: Session) -> None:
        """Initialize IngredientService with DB session."""
        self.db = db
        self.warehouse_service = WarehouseService(db)

    def get_by_id(self, ingredient_id: str) -> Ingredient | None:
        """Return a non-deleted ingredient by UUID."""
        return (
            self.db.query(Ingredient)
            .filter(Ingredient.id == ingredient_id, Ingredient.is_deleted.is_(False))
            .first()
        )

    def list_ingredients(
        self,
        *,
        category: str | None = None,
        keyword: str | None = None,
    ) -> list[Ingredient]:
        """List non-deleted ingredients with optional category/keyword filtering."""
        query = self.db.query(Ingredient).filter(Ingredient.is_deleted.is_(False))
        if category:
            query = query.filter(Ingredient.category == category)
        if keyword:
            pattern = f"%{keyword}%"
            query = query.filter(or_(Ingredient.name.ilike(pattern), Ingredient.sku.ilike(pattern)))
        return query.order_by(Ingredient.name.asc()).all()

    def _resolve_unique_sku(
        self,
        raw_sku: str | None,
        *,
        exclude_id: str | None = None,
    ) -> str:
        """Normalize an internal SKU or auto-generate NVL-XXXXXXXX and enforce uniqueness."""
        clean = raw_sku.strip().upper() if raw_sku and raw_sku.strip() else ""
        if not clean:
            return f"NVL-{uuid4().hex[:8].upper()}"
        query = self.db.query(Ingredient).filter(
            Ingredient.sku == clean,
            Ingredient.is_deleted.is_(False),
        )
        if exclude_id is not None:
            query = query.filter(Ingredient.id != exclude_id)
        if query.first() is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "INGREDIENT_SKU_EXISTS",
                    "message": f"Ingredient SKU '{clean}' already exists",
                },
            )
        return clean

    def create(self, data: IngredientCreateRequest, *, actor_id: str) -> Ingredient:
        """Create ingredient, require primary_expiry_date when physical > 0, bind default stock."""
        if data.initial_quantity > Decimal("0") and data.primary_expiry_date is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "code": "PRIMARY_EXPIRY_REQUIRED",
                    "message": "primary_expiry_date is required when initial_quantity > 0",
                },
            )
        duplicate = (
            self.db.query(Ingredient)
            .filter(Ingredient.name == data.name, Ingredient.is_deleted.is_(False))
            .first()
        )
        if duplicate is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "INGREDIENT_EXISTS",
                    "message": f"Ingredient '{data.name}' already exists",
                },
            )
        warehouse = self.warehouse_service.get_default_for_branch(data.branch_id)
        resolved_sku = self._resolve_unique_sku(data.sku)
        ingredient = Ingredient(
            sku=resolved_sku,
            name=data.name,
            category=data.category,
            unit=data.unit,
            unit_cost=data.unit_cost,
            min_threshold=data.min_threshold,
            opened_shelf_life_hours=data.opened_shelf_life_hours,
            supplier_ref=data.supplier_ref,
            is_active=data.is_active,
            is_deleted=False,
        )
        self.db.add(ingredient)
        self.db.flush()

        stock = Stock(
            warehouse_id=warehouse.id,
            ingredient_id=ingredient.id,
            quantity_on_hand=data.initial_quantity,
            reserved_quantity=Decimal("0.0000"),
            primary_expiry_date=data.primary_expiry_date,
            version=1,
            is_deleted=False,
        )
        self.db.add(stock)
        self.db.flush()

        if data.initial_quantity > Decimal("0"):
            self.db.add(
                StockLedger(
                    stock_id=stock.id,
                    warehouse_id=warehouse.id,
                    ingredient_id=ingredient.id,
                    change_type=StockLedgerType.INITIAL,
                    quantity_change=data.initial_quantity,
                    balance_before=Decimal("0.0000"),
                    balance_after=data.initial_quantity,
                    reference_type="INGREDIENT_OPENING",
                    reference_id=ingredient.id,
                    actor_id=actor_id,
                    reason="Initial stock on ingredient creation",
                    is_deleted=False,
                )
            )
        self.db.commit()
        self.db.refresh(ingredient)
        return ingredient

    def update(self, ingredient_id: str, data: IngredientUpdateRequest) -> Ingredient:
        """Update non-price ingredient fields (UC-018 AF 1a)."""
        ingredient = self.get_by_id(ingredient_id)
        if ingredient is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "code": "INGREDIENT_NOT_FOUND",
                    "message": "Ingredient not found",
                },
            )
        if data.name is not None and data.name != ingredient.name:
            dup = (
                self.db.query(Ingredient)
                .filter(
                    Ingredient.name == data.name,
                    Ingredient.is_deleted.is_(False),
                    Ingredient.id != ingredient.id,
                )
                .first()
            )
            if dup is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "code": "INGREDIENT_EXISTS",
                        "message": "Ingredient name already used",
                    },
                )
            ingredient.name = data.name
        if data.sku is not None:
            ingredient.sku = self._resolve_unique_sku(data.sku, exclude_id=ingredient.id)
        for field in (
            "category",
            "unit",
            "min_threshold",
            "opened_shelf_life_hours",
            "supplier_ref",
            "is_active",
        ):
            val = getattr(data, field)
            if val is not None:
                setattr(ingredient, field, val)
        self.db.commit()
        self.db.refresh(ingredient)
        return ingredient

    def update_price(
        self,
        ingredient_id: str,
        new_unit_cost: Decimal,
        *,
        updated_by: str,
    ) -> IngredientPriceEntryResponse:
        """Update unit_cost and append IngredientPriceHistory atomically (UC-037)."""
        ingredient = self.get_by_id(ingredient_id)
        if ingredient is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "code": "INGREDIENT_NOT_FOUND",
                    "message": "Ingredient not found",
                },
            )
        old_cost = ingredient.unit_cost
        ingredient.unit_cost = new_unit_cost
        self.db.add(
            IngredientPriceHistory(
                ingredient_id=ingredient.id,
                old_unit_cost=old_cost,
                new_unit_cost=new_unit_cost,
                updated_by=updated_by,
                effective_at=datetime.now(UTC),
            )
        )
        self.db.commit()
        self.db.refresh(ingredient)
        return self._build_price_entry(ingredient)

    def _build_price_entry(self, ingredient: Ingredient) -> IngredientPriceEntryResponse:
        """Assemble current unit_cost plus historical audit entries for one ingredient."""
        histories = (
            self.db.query(IngredientPriceHistory)
            .filter(IngredientPriceHistory.ingredient_id == ingredient.id)
            .order_by(IngredientPriceHistory.effective_at.desc())
            .all()
        )
        return IngredientPriceEntryResponse(
            ingredient_id=ingredient.id,
            name=ingredient.name,
            category=ingredient.category,
            unit=ingredient.unit,
            unit_cost=ingredient.unit_cost,
            history=[IngredientPriceHistoryResponse.model_validate(h) for h in histories],
        )

    def list_prices(self, branch_id: str | None = None) -> list[IngredientPriceEntryResponse]:
        """List ingredient unit prices and audit histories optionally scoped by branch."""
        if branch_id:
            warehouse = self.warehouse_service.get_default_for_branch(branch_id)
            stocked_ids = [
                row.ingredient_id
                for row in self.db.query(Stock)
                .filter(Stock.warehouse_id == warehouse.id, Stock.is_deleted.is_(False))
                .all()
            ]
            if not stocked_ids:
                return []
            ingredients = (
                self.db.query(Ingredient)
                .filter(Ingredient.id.in_(stocked_ids), Ingredient.is_deleted.is_(False))
                .order_by(Ingredient.name.asc())
                .all()
            )
        else:
            ingredients = self.list_ingredients()
        return [self._build_price_entry(ing) for ing in ingredients]

    def soft_delete(self, ingredient_id: str) -> None:
        """Soft-delete an ingredient while preserving BOM and ledger history (BR-017)."""
        ingredient = self.get_by_id(ingredient_id)
        if ingredient is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "code": "INGREDIENT_NOT_FOUND",
                    "message": "Ingredient not found",
                },
            )
        ingredient.is_deleted = True
        ingredient.is_active = False
        self.db.commit()
