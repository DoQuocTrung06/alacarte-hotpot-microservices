"""ShelfLifeLabelCreateRequest schema for POST /api/v1/shelf-life/labels (UC-038)."""

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app.models.shelf_life_item_type import ShelfLifeItemType


class ShelfLifeLabelCreateRequest(BaseModel):
    """Kitchen request to print a Date label for an opened package or prep batch."""

    branch_id: str = Field(..., min_length=1, max_length=36)
    label_type: ShelfLifeItemType
    rule_id: str | None = Field(default=None, min_length=1, max_length=36)
    prep_template_id: str | None = Field(default=None, min_length=1, max_length=36)
    batch_qty_label: str = Field(..., min_length=1, max_length=50)
    deduct_stock_qty: Decimal = Field(..., gt=Decimal("0"))
    prepared_at: datetime | None = Field(default=None)
    lot_no: str | None = Field(default=None, min_length=1, max_length=50)
    expiry_date: datetime | None = Field(default=None)
    received_qty: Decimal | None = Field(default=None, gt=Decimal("0"))
    unit: str | None = Field(default=None, min_length=1, max_length=20)
    disposal_note: str | None = Field(default=None, max_length=500)

    model_config = ConfigDict(extra="forbid")
