"""RabbitMQ event consumer for processing events from the message broker."""

import asyncio
from contextlib import nullcontext

import aio_pika
from aio_pika.abc import AbstractChannel, AbstractQueue, AbstractRobustConnection
from sqlalchemy.orm import Session, sessionmaker

from shared.events.envelope import EventEnvelope
from shared.metrics.context import metrics_context
from shared.metrics.metrics_bundle import MetricsBundle
from shared.outbox.consumer import EventConsumer
from shared.outbox.deduplicating_consumer import DeduplicatingConsumer
from shared.outbox.processed_event import ProcessedEvent


class RabbitMQEventConsumer:
    """Consumes events from RabbitMQ and processes them via DeduplicatingConsumer."""

    def __init__(
        self,
        rabbitmq_url: str,
        exchange_name: str,
        queue_name: str,
        consumer: EventConsumer,
        consumer_name: str,
        session_factory: sessionmaker[Session],
        *,
        metrics: MetricsBundle | None = None,
        prefetch_count: int = 10,
    ) -> None:
        """Initialize the RabbitMQ event consumer."""
        self.rabbitmq_url = rabbitmq_url
        self.exchange_name = exchange_name
        self.queue_name = queue_name
        self.consumer = consumer
        self.consumer_name = consumer_name
        self.session_factory = session_factory
        self.metrics = metrics
        self.prefetch_count = prefetch_count
        self._connection: AbstractRobustConnection | None = None
        self._channel: AbstractChannel | None = None
        self._queue: AbstractQueue | None = None
        self._dedup_consumer = DeduplicatingConsumer(
            consumer=consumer,
            consumer_name=consumer_name,
            model=ProcessedEvent,
            metrics=metrics,
        )

    async def _ensure_connection(self) -> AbstractChannel:
        """Lazily establish a robust AMQP connection and channel."""
        if self._connection is None or self._connection.is_closed:
            self._connection = await aio_pika.connect_robust(self.rabbitmq_url)
            self._channel = await self._connection.channel()
            await self._channel.set_qos(prefetch_count=self.prefetch_count)
        if self._channel is None or self._channel.is_closed:
            self._channel = await self._connection.channel()
            await self._channel.set_qos(prefetch_count=self.prefetch_count)
        return self._channel

    async def _declare_queue(self) -> AbstractQueue:
        """Declare and bind the queue to the exchange."""
        channel = await self._ensure_connection()
        exchange = await channel.declare_exchange(
            self.exchange_name,
            aio_pika.ExchangeType.TOPIC,
            durable=True,
        )
        queue = await channel.declare_queue(self.queue_name, durable=True)
        await queue.bind(exchange, routing_key="#")
        self._queue = queue
        return queue

    async def _connect_with_retry(
        self, max_attempts: int = 30, delay_seconds: float = 2.0
    ) -> AbstractQueue:
        """Declare the queue, retrying while the broker is unreachable."""
        last_error: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            try:
                return await self._declare_queue()
            except Exception as exc:
                last_error = exc
                self._connection = None
                self._channel = None
                if attempt < max_attempts:
                    await asyncio.sleep(delay_seconds)
        if last_error is not None:
            raise last_error
        raise RuntimeError("RabbitMQ connection retry exhausted without capturing an error.")

    async def start_consuming(self) -> None:
        """Start consuming events from the queue, retrying until the broker is reachable."""
        queue = await self._connect_with_retry()

        async with queue.iterator() as queue_iter:
            async for message in queue_iter:
                async with message.process():
                    try:
                        event = EventEnvelope.model_validate_json(message.body.decode("utf-8"))
                        session = self.session_factory()
                        try:
                            with (
                                metrics_context(self.metrics)
                                if self.metrics is not None
                                else nullcontext()
                            ):
                                self._dedup_consumer.process(event, session)
                            session.commit()
                        except Exception:
                            session.rollback()
                            raise
                        finally:
                            session.close()
                    except Exception as exc:
                        # Log error but don't requeue - let it go to DLQ via publisher retry logic
                        if self.metrics is not None:
                            self.metrics.record_dlq_message(
                                "unknown", "unknown", f"consumer_error: {exc}"
                            )

    async def close(self) -> None:
        """Close the RabbitMQ connection."""
        if self._channel is not None and not self._channel.is_closed:
            await self._channel.close()
        if self._connection is not None and not self._connection.is_closed:
            await self._connection.close()
        self._channel = None
        self._connection = None
        self._queue = None
