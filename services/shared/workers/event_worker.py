"""Event worker orchestrating outbox relay and RabbitMQ event consumption."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, nullcontext

from sqlalchemy.orm import Session, sessionmaker

from shared.metrics.context import metrics_context
from shared.metrics.metrics_bundle import MetricsBundle
from shared.outbox.consumer import EventConsumer
from shared.outbox.event_outbox import EventOutbox
from shared.outbox.outbox_relay import OutboxRelay
from shared.outbox.rabbitmq_event_consumer import RabbitMQEventConsumer
from shared.outbox.rabbitmq_publisher import RabbitMQEventPublisher


class EventWorker:
    """Background worker for outbox relay and event consumption."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        rabbitmq_url: str,
        exchange_name: str,
        queue_name: str,
        consumer: EventConsumer,
        consumer_name: str,
        service_name: str,
        *,
        metrics: MetricsBundle | None = None,
        relay_interval_seconds: int = 10,
        batch_size: int = 50,
        max_retries: int = 5,
    ) -> None:
        """Initialize the event worker."""
        self.session_factory = session_factory
        self.rabbitmq_url = rabbitmq_url
        self.exchange_name = exchange_name
        self.queue_name = queue_name
        self.consumer = consumer
        self.consumer_name = consumer_name
        self.service_name = service_name
        self.metrics = metrics
        self.relay_interval_seconds = relay_interval_seconds
        self.batch_size = batch_size
        self.max_retries = max_retries

        self._publisher: RabbitMQEventPublisher | None = None
        self._relay: OutboxRelay | None = None
        self._consumer: RabbitMQEventConsumer | None = None
        self._relay_task: asyncio.Task[None] | None = None
        self._consumer_task: asyncio.Task[None] | None = None
        self._gauge_task: asyncio.Task[None] | None = None
        self._running = False

    async def start(self) -> None:
        """Start the worker background tasks."""
        if self._running:
            return

        self._publisher = RabbitMQEventPublisher(
            rabbitmq_url=self.rabbitmq_url,
            exchange_name=self.exchange_name,
            metrics=self.metrics,
        )
        self._relay = OutboxRelay(
            publisher=self._publisher,
            model=EventOutbox,
            max_retries=self.max_retries,
            metrics=self.metrics,
        )
        self._consumer = RabbitMQEventConsumer(
            rabbitmq_url=self.rabbitmq_url,
            exchange_name=self.exchange_name,
            queue_name=self.queue_name,
            consumer=self.consumer,
            consumer_name=self.consumer_name,
            session_factory=self.session_factory,
            metrics=self.metrics,
        )

        self._running = True
        self._relay_task = asyncio.create_task(self._run_relay_loop())
        self._consumer_task = asyncio.create_task(self._run_consumer_loop())
        self._gauge_task = asyncio.create_task(self._run_gauge_loop())

    async def stop(self) -> None:
        """Stop the worker background tasks."""
        self._running = False

        for task in (self._relay_task, self._consumer_task, self._gauge_task):
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        if self._publisher is not None:
            await self._publisher.close()

        self._relay_task = None
        self._consumer_task = None
        self._gauge_task = None
        self._publisher = None
        self._relay = None
        self._consumer = None

    async def _run_relay_loop(self) -> None:
        """Periodically relay pending outbox events."""
        while self._running:
            try:
                await asyncio.sleep(self.relay_interval_seconds)
                session = self.session_factory()
                try:
                    with (
                        metrics_context(self.metrics) if self.metrics is not None else nullcontext()
                    ):
                        if self._relay is not None:
                            await self._relay.relay_pending_async(
                                session, batch_size=self.batch_size
                            )
                finally:
                    session.close()
            except asyncio.CancelledError:
                break
            except Exception:
                # Log error but continue loop
                await asyncio.sleep(1)

    async def _run_consumer_loop(self) -> None:
        """Consume events, restarting the consumer if it ever stops unexpectedly."""
        while self._running:
            try:
                if self._consumer is not None:
                    await self._consumer.start_consuming()
            except asyncio.CancelledError:
                break
            except Exception:
                # Log error but continue loop
                await asyncio.sleep(1)

    async def _run_gauge_loop(self) -> None:
        """Periodically update outbox_pending_total gauge from DB."""
        while self._running:
            try:
                await asyncio.sleep(self.relay_interval_seconds)
                if not self._running or self.metrics is None:
                    break
                session = self.session_factory()
                try:
                    with metrics_context(self.metrics):
                        pending_count = (
                            session.query(EventOutbox)
                            .filter(EventOutbox.published_at.is_(None))
                            .count()
                        )
                        self.metrics.outbox_pending_total.labels(
                            service=self.service_name, event_type="all"
                        ).set(pending_count)
                finally:
                    session.close()
            except asyncio.CancelledError:
                break
            except Exception:
                await asyncio.sleep(1)


@asynccontextmanager
async def lifespan_worker(worker: EventWorker) -> AsyncIterator[None]:
    """Lifespan context manager for EventWorker."""
    await worker.start()
    try:
        yield
    finally:
        await worker.stop()
