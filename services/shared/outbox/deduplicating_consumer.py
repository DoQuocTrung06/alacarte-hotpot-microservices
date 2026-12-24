"""DeduplicatingConsumer enforcing idempotent event processing per event_id."""

from contextlib import nullcontext

from sqlalchemy.orm import Session

from shared.events.envelope import EventEnvelope
from shared.metrics.context import metrics_context
from shared.metrics.metrics_bundle import MetricsBundle
from shared.outbox.consumer import EventConsumer
from shared.outbox.processed_event import ProcessedEvent
from shared.outbox.processed_event_mixin import ProcessedEventMixin


class DeduplicatingConsumer:
    """Wraps an EventConsumer with transactional processed_events deduplication."""

    def __init__(
        self,
        consumer: EventConsumer,
        consumer_name: str,
        model: type[ProcessedEventMixin] = ProcessedEvent,
        metrics: MetricsBundle | None = None,
    ) -> None:
        """Initialize the deduplicating consumer."""
        self.consumer = consumer
        self.consumer_name = consumer_name
        self.model = model
        self.metrics = metrics
        if metrics is not None:
            # Touch the counter so the series is exported even before the first
            # duplicate is skipped; Grafana then shows 0 instead of "no data".
            metrics.dedup_duplicates_total.labels(consumer=consumer_name, event_type="any").inc(0)

    def process(self, event: EventEnvelope, session: Session) -> bool:
        """Process an event once; return False when event_id was already recorded."""
        event_id_str = str(event.event_id)
        existing = (
            session.query(self.model)
            .filter(
                self.model.event_id == event_id_str,
                self.model.consumer_name == self.consumer_name,
            )
            .first()
        )
        if existing is not None:
            if self.metrics is not None:
                self.metrics.record_dedup_duplicate(self.consumer_name, event.event_type)
            return False

        with metrics_context(self.metrics) if self.metrics is not None else nullcontext():
            self.consumer.handle(event, session)

        processed = self.model()
        processed.event_id = event_id_str
        processed.consumer_name = self.consumer_name
        session.add(processed)
        return True
