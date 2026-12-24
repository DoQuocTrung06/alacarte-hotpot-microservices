"""Pydantic schemas for persisted KDS shift-prep temporary memory."""

from pydantic import BaseModel, ConfigDict, Field


class KdsPrepItemSchema(BaseModel):
    """Single prepared ingredient row stored inside a KDS shift-prep snapshot."""

    ingredient_id: str
    sku: str
    name: str
    unit: str
    synced_stock_qty: float = Field(ge=0)
    prepared_qty: float = Field(ge=0)
    min_alert_qty: float = Field(ge=0)
    related_dish_names: list[str] = Field(default_factory=list)


class KdsShiftPrepUpsertRequest(BaseModel):
    """Request payload to save or overwrite a branch's KDS shift-prep cache."""

    branch_id: str
    shift_date: str
    prepared_at: str
    baseline_order_ids: list[str] = Field(default_factory=list)
    items: list[KdsPrepItemSchema] = Field(default_factory=list)


class KdsShiftPrepResponse(BaseModel):
    """Serialized KDS shift-prep cache snapshot returned to all KDS clients."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    branch_id: str
    shift_date: str
    prepared_at: str
    baseline_order_ids: list[str]
    items: list[KdsPrepItemSchema]
