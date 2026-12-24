"""Service layer managing KDS shift-prep cache rows without mutating inventory stock."""

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.models.kds_shift_prep import KdsShiftPrep
from app.schemas.availability.kds_shift_prep_schema import KdsShiftPrepUpsertRequest


class KdsShiftPrepService:
    """CRUD service for branch-and-date scoped KDS temporary shift prep snapshots."""

    def __init__(self, db: Session) -> None:
        """Initialize KdsShiftPrepService with SQLAlchemy session."""
        self.db = db

    def get_session(self, branch_id: str, shift_date: str) -> KdsShiftPrep | None:
        """Return the stored KDS shift-prep snapshot for a branch and date."""
        return (
            self.db.query(KdsShiftPrep)
            .filter(
                KdsShiftPrep.branch_id == branch_id,
                KdsShiftPrep.shift_date == shift_date,
            )
            .first()
        )

    def upsert_session(self, payload: KdsShiftPrepUpsertRequest) -> KdsShiftPrep:
        """Create or replace the KDS shift-prep snapshot without altering stock tables."""
        serialized_items: list[dict[str, object]] = [
            item.model_dump() for item in payload.items
        ]
        existing = self.get_session(payload.branch_id, payload.shift_date)
        if existing is not None:
            existing.prepared_at = payload.prepared_at
            existing.baseline_order_ids = list(payload.baseline_order_ids)
            existing.items = serialized_items
            existing.updated_at = datetime.now(UTC)
            record = existing
        else:
            record = KdsShiftPrep(
                branch_id=payload.branch_id,
                shift_date=payload.shift_date,
                prepared_at=payload.prepared_at,
                baseline_order_ids=list(payload.baseline_order_ids),
                items=serialized_items,
            )
            self.db.add(record)
        self.db.commit()
        self.db.refresh(record)
        return record

    def delete_session(self, branch_id: str, shift_date: str) -> bool:
        """Delete the KDS shift-prep snapshot for a branch and date if present."""
        existing = self.get_session(branch_id, shift_date)
        if existing is None:
            return False
        self.db.delete(existing)
        self.db.commit()
        return True
