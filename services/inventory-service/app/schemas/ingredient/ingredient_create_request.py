"""IngredientCreateRequest schema for POST /api/v1/ingredients (UC-018)."""

from datetime import date
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class IngredientCreateRequest(BaseModel):
    """Payload to create an ingredient with optional initial stock for a branch."""

    branch_id: str = Field(..., min_length=1, max_length=36)
    sku: str | None = Field(default=None, max_length=64)
    name: str = Field(..., min_length=1, max_length=255)
    category: str = Field(default="GENERAL", min_length=1, max_length=100)
    unit: str = Field(..., min_length=1, max_length=20)
    unit_cost: Decimal = Field(default=Decimal("0.0000"), ge=Decimal("0"))
    min_threshold: Decimal = Field(default=Decimal("0.0000"), ge=Decimal("0"))
    opened_shelf_life_hours: int = Field(default=24, ge=1)
    supplier_ref: str | None = Field(default=None, max_length=255)
    initial_quantity: Decimal = Field(default=Decimal("0.0000"), ge=Decimal("0"))
    primary_expiry_date: date | None = Field(default=None)
    is_active: bool = Field(default=True)

    model_config = ConfigDict(extra="forbid")
