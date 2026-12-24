"""Concrete RabbitMQ EventPublisher using aio-pika with durable topic exchanges."""

import asyncio

import aio_pika
from aio_pika.abc import AbstractChannel, AbstractRobustConnection

from shared.events.envelope import EventEnvelope
from shared.metrics.metrics_bundle import MetricsBundle
from shared.outbox.publisher import EventPublisher


class RabbitMQEventPublisher(EventPublisher):
    """Publishes EventEnvelope messages to RabbitMQ topic exchanges and DLQ."""

    def __init__(
        self,
        rabbitmq_url: str,
        exchange_name: str,
        dlq_exchange_name: str = "dlq.events",
        metrics: MetricsBundle | None = None,
    ) -> None:
        """Configure RabbitMQ connection and exchange targets."""
        self.rabbitmq_url = rabbitmq_url
        self.exchange_name = exchange_name
        self.dlq_exchange_name = dlq_exchange_name
        self.metrics = metrics
        self._connection: AbstractRobustConnection | None = None
        self._channel: AbstractChannel | None = None

    async def _ensure_channel(self) -> AbstractChannel:
        """Lazily establish a robust AMQP connection and channel."""
        if self._connection is None or self._connection.is_closed:
            self._connection = await aio_pika.connect_robust(self.rabbitmq_url)
            self._channel = await self._connection.channel()
        if self._channel is None or self._channel.is_closed:
            self._channel = await self._connection.channel()
        return self._channel

    async def publish_async(
        self, event: EventEnvelope, *, exchange_name: str | None = None
    ) -> None:
        """Publish an EventEnvelope asynchronously to a durable topic exchange."""
        channel = await self._ensure_channel()
        target_exchange = exchange_name or self.exchange_name
        exchange = await channel.declare_exchange(
            target_exchange,
            aio_pika.ExchangeType.TOPIC,
            durable=True,
        )
        body = event.model_dump_json().encode("utf-8")
        message = aio_pika.Message(
            body=body,
            content_type="application/json",
            delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
            message_id=str(event.event_id),
            correlation_id=str(event.correlation_id) if event.correlation_id else None,
        )
        await exchange.publish(message, routing_key=event.event_type)

    async def publish_dlq_async(self, event: EventEnvelope, reason: str) -> None:
        """Route a failed event to the configured dead letter exchange."""
        dlq_event = EventEnvelope(
            event_id=event.event_id,
            event_type=event.event_type,
            version=event.version,
            timestamp=event.timestamp,
            correlation_id=event.correlation_id,
            causation_id=event.causation_id,
            producer=event.producer,
            payload={"original_payload": event.payload, "dlq_reason": reason},
        )
        await self.publish_async(dlq_event, exchange_name=self.dlq_exchange_name)
        if self.metrics is not None:
            self.metrics.record_dlq_message(event.producer, event.event_type, reason)

    def publish(self, event: EventEnvelope) -> None:
        """Synchronously publish an EventEnvelope when invoked from sync workers.

        Detects if an event loop is already running and schedules the async publish
        accordingly to avoid "asyncio.run() cannot be called from a running event loop".
        """
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # No running loop - safe to use asyncio.run()
            asyncio.run(self.publish_async(event))
        else:
            # Running loop exists - schedule and wait for completion
            future = asyncio.run_coroutine_threadsafe(self.publish_async(event), loop)
            future.result()

    async def close(self) -> None:
        """Close the RabbitMQ channel and connection."""
        if self._channel is not None and not self._channel.is_closed:
            await self._channel.close()
        if self._connection is not None and not self._connection.is_closed:
            await self._connection.close()
        self._channel = None
        self._connection = None
