"""ShelfLifeLabelDisposeRequest schema for POST /api/v1/shelf-life/labels/{id}/dispose (UC-038)."""

from pydantic import BaseModel, ConfigDict, Field


class ShelfLifeLabelDisposeRequest(BaseModel):
    """Approval payload for disposing an expired batch."""

    disposal_note: str | None = Field(default=None, max_length=500)

    model_config = ConfigDict(extra="forbid")
