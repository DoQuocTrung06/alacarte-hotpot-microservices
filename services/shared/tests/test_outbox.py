"""Unit tests for portable SQLite/PostgreSQL outbox, deduplication, and relay."""

import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from prometheus_client import Counter, Gauge, Histogram
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from shared.events.envelope import EventEnvelope
from shared.metrics.metrics_bundle import MetricsBundle
from shared.outbox.consumer import EventConsumer
from shared.outbox.deduplicating_consumer import DeduplicatingConsumer
from shared.outbox.event_outbox import EventOutbox
from shared.outbox.models import SharedBase
from shared.outbox.outbox_publisher import OutboxPublisher
from shared.outbox.outbox_relay import OutboxRelay
from shared.outbox.publisher import EventPublisher

pytestmark = pytest.mark.unit


class RecordingConsumer(EventConsumer):
    """Test consumer recording handled event IDs."""

    def __init__(self) -> None:
        """Initialize handled event tracker."""
        self.handled: list[str] = []

    def handle(self, event: EventEnvelope, session: Session) -> None:
        """Record the event_id."""
        self.handled.append(str(event.event_id))


class StubPublisher(EventPublisher):
    """Test publisher that can either succeed or fail on demand."""

    def __init__(self, *, should_fail: bool = False) -> None:
        """Configure stub failure mode."""
        self.should_fail = should_fail
        self.published: list[EventEnvelope] = []

    def publish(self, event: EventEnvelope) -> None:
        """Publish or raise RuntimeError."""
        if self.should_fail:
            raise RuntimeError("broker down")
        self.published.append(event)


def test_outbox_publisher_relay_and_deduplication_on_sqlite() -> None:
    """Verify portable JSON outbox, retry tracking, and single-PK dedup on SQLite."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SharedBase.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine)

    with session_factory() as db:
        outbox = OutboxPublisher(db)
        staged = outbox.add_event(
            event_type="OrderConfirmed",
            aggregate_type="Order",
            aggregate_id=uuid4(),
            payload={"order_id": "ord-1"},
            producer="order-service",
            correlation_id=uuid4(),
            version=2,
        )
        db.commit()
        assert staged.version == 2

        failing_relay = OutboxRelay(StubPublisher(should_fail=True), max_retries=3)
        pub_count, fail_count = failing_relay.relay_pending(db)
        assert (pub_count, fail_count) == (0, 1)

        ok_publisher = StubPublisher(should_fail=False)
        ok_relay = OutboxRelay(ok_publisher, max_retries=3)
        pub_count, fail_count = ok_relay.relay_pending(db)
        assert (pub_count, fail_count) == (1, 0)
        assert len(ok_publisher.published) == 1
        assert db.query(EventOutbox).filter(EventOutbox.published_at.is_not(None)).count() == 1

        envelope = ok_publisher.published[0]
        inner = RecordingConsumer()
        dedup = DeduplicatingConsumer(inner, consumer_name="inventory-service")
        assert dedup.process(envelope, db) is True
        db.commit()
        assert dedup.process(envelope, db) is False
        assert inner.handled == [str(envelope.event_id)]

    engine.dispose()


def test_outbox_relay_async_path() -> None:
    """Verify async relay path when publisher has publish_async."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SharedBase.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine)

    with session_factory() as db:
        outbox = OutboxPublisher(db)
        outbox.add_event(
            event_type="OrderConfirmed",
            aggregate_type="Order",
            aggregate_id=uuid4(),
            payload={"order_id": "ord-1"},
            producer="order-service",
            correlation_id=uuid4(),
            version=2,
        )
        db.commit()

        async_publisher = AsyncMock()
        async_publisher.publish_async = AsyncMock()
        relay = OutboxRelay(async_publisher, max_retries=3)

        pub_count, fail_count = asyncio.run(relay.relay_pending_async(db))
        assert (pub_count, fail_count) == (1, 0)
        async_publisher.publish_async.assert_called_once()

    engine.dispose()


def test_outbox_relay_with_metrics() -> None:
    """Verify metrics are recorded on retry."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SharedBase.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine)

    with session_factory() as db:
        outbox = OutboxPublisher(db)
        outbox.add_event(
            event_type="OrderConfirmed",
            aggregate_type="Order",
            aggregate_id=uuid4(),
            payload={"order_id": "ord-1"},
            producer="order-service",
            correlation_id=uuid4(),
            version=2,
        )
        db.commit()

        metrics = MetricsBundle()
        failing_publisher = StubPublisher(should_fail=True)
        relay = OutboxRelay(failing_publisher, max_retries=3, metrics=metrics)

        pub_count, fail_count = relay.relay_pending(db)
        assert (pub_count, fail_count) == (0, 1)
        # Verify metrics were called - check samples
        samples = next(iter(metrics.outbox_retry_total.collect())).samples
        assert any(s.value == 1.0 for s in samples)

    engine.dispose()


def test_metrics_bundle_domain_methods() -> None:
    """Verify domain metrics methods work."""
    metrics = MetricsBundle()

    # Test all domain metric methods
    metrics.record_order_confirmed("branch-1")
    metrics.record_order_cancelled("customer_request")
    metrics.record_payment_succeeded("cash", "internal")
    metrics.set_payments_pending("PENDING_CASH", 5)
    metrics.record_payment_reconciliation_required("amount_mismatch")
    metrics.set_stock_holds_active("PROTECTED", 10)
    metrics.observe_stock_hold_age("PROTECTED", 30.5)
    metrics.record_stock_consumed("branch-1")
    metrics.record_stock_reconciled("stocktake")
    metrics.set_voucher_holds_active("AVAILABLE", 3)
    metrics.record_voucher_consumed("campaign-1")
    metrics.record_outbox_retry("order-service", "OrderConfirmed")
    metrics.record_dlq_message("order-service", "OrderConfirmed", "max_retries")
    metrics.record_dedup_duplicate("inventory-service", "OrderConfirmed")

    # Verify all counters/gauges have values using collect()

    def get_counter_value(counter: Counter, labels: dict[str, str]) -> float:
        for sample in next(iter(counter.collect())).samples:
            if sample.labels == labels:
                return float(sample.value)
        return 0.0

    def get_gauge_value(gauge: Gauge, labels: dict[str, str]) -> float:
        for sample in next(iter(gauge.collect())).samples:
            if sample.labels == labels:
                return float(sample.value)
        return 0.0

    def get_histogram_sum(histogram: Histogram, labels: dict[str, str]) -> float:
        for sample in next(iter(histogram.collect())).samples:
            if sample.labels == labels and sample.name.endswith("_sum"):
                return float(sample.value)
        return 0.0

    assert get_counter_value(metrics.orders_confirmed_total, {"branch_id": "branch-1"}) == 1
    assert get_counter_value(metrics.orders_cancelled_total, {"reason": "customer_request"}) == 1
    assert (
        get_counter_value(
            metrics.payments_succeeded_total, {"method": "cash", "provider": "internal"}
        )
        == 1
    )
    assert get_gauge_value(metrics.payments_pending_total, {"status": "PENDING_CASH"}) == 5
    assert (
        get_counter_value(
            metrics.payment_reconciliation_required_total, {"reason": "amount_mismatch"}
        )
        == 1
    )
    assert get_gauge_value(metrics.stock_holds_active, {"status": "PROTECTED"}) == 10
    assert get_histogram_sum(metrics.stock_holds_aged_seconds, {"status": "PROTECTED"}) == 30.5
    assert get_counter_value(metrics.stock_consumed_total, {"branch_id": "branch-1"}) == 1
    assert get_counter_value(metrics.stock_reconciled_total, {"operation": "stocktake"}) == 1
    assert get_gauge_value(metrics.voucher_holds_active, {"status": "AVAILABLE"}) == 3
    assert get_counter_value(metrics.voucher_consumed_total, {"campaign_id": "campaign-1"}) == 1
    assert (
        get_counter_value(
            metrics.outbox_retry_total, {"service": "order-service", "event_type": "OrderConfirmed"}
        )
        == 1
    )
    assert (
        get_counter_value(
            metrics.dlq_messages_total,
            {"service": "order-service", "event_type": "OrderConfirmed", "reason": "max_retries"},
        )
        == 1
    )
    assert (
        get_counter_value(
            metrics.dedup_duplicates_total,
            {"consumer": "inventory-service", "event_type": "OrderConfirmed"},
        )
        == 1
    )
