"""Consumer module."""

from abc import ABC, abstractmethod

from sqlalchemy.orm import Session

from shared.events.envelope import EventEnvelope


class EventConsumer(ABC):
    """Abstract event consumer interface."""

    @abstractmethod
    def handle(self, event: EventEnvelope, session: Session) -> None:
        """Handle an event within a database transaction."""
        ...
