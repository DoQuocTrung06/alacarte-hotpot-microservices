"""WasteDisposalCreateRequest schema for POST /api/v1/waste-disposals (UC-039)."""

from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class WasteDisposalCreateRequest(BaseModel):
    """Manager waste/loss voucher payload."""

    branch_id: str = Field(..., min_length=1, max_length=36)
    ingredient_id: str = Field(..., min_length=1, max_length=36)
    quantity: Decimal = Field(..., gt=Decimal("0"))
    reason_category: str = Field(..., min_length=1, max_length=100)
    reason_detail: str | None = Field(default=None, max_length=1000)

    model_config = ConfigDict(extra="forbid")
