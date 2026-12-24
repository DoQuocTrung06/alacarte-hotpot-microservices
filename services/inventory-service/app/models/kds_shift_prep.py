"""SQLAlchemy model for branch-scoped KDS start-of-shift temporary prep cache."""

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import JSON, DateTime, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class KdsShiftPrep(Base):
    """Stores KDS temporary shift-prep memory separately from accounting stock."""

    __tablename__ = "kds_shift_preps"
    __table_args__ = (
        UniqueConstraint("branch_id", "shift_date", name="uq_kds_shift_preps_branch_date"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    branch_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    shift_date: Mapped[str] = mapped_column(String(16), nullable=False)
    prepared_at: Mapped[str] = mapped_column(String(64), nullable=False)
    baseline_order_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    items: Mapped[list[dict[str, object]]] = mapped_column(JSON, nullable=False, default=list)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )
