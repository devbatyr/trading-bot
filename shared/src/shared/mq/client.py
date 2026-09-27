"""RabbitMQ async client using aio-pika."""

import json
from collections.abc import Callable
from typing import Any, Optional

import aio_pika
from aio_pika import DeliveryMode, ExchangeType, Message

from shared.config import get_config
from shared.events.base import BaseEvent
from shared.logger import get_logger
from shared.mq.constants import ALL_QUEUES, EXCHANGE_TRADING, EXCHANGE_TYPE

logger = get_logger(__name__)


class RabbitMQClient:
    """Async RabbitMQ client."""

    def __init__(self, url: Optional[str] = None):
        self.url = url or get_config().rabbitmq_url
        self.connection: Optional[aio_pika.RobustConnection] = None
        self.channel: Optional[aio_pika.Channel] = None
        self.exchange: Optional[aio_pika.Exchange] = None

    async def connect(self) -> None:
        """Establish connection to RabbitMQ."""
        try:
            self.connection = await aio_pika.connect_robust(self.url)
            self.channel = await self.connection.channel()
            self.exchange = await self.channel.declare_exchange(
                EXCHANGE_TRADING,
                ExchangeType.TOPIC,
                durable=True,
            )
            logger.info("Connected to RabbitMQ")
        except Exception as e:
            logger.error("Failed to connect to RabbitMQ", error=str(e))
            raise

    async def setup_queues(self) -> None:
        """Declare all queues and bind to exchange."""
        if not self.channel or not self.exchange:
            raise RuntimeError("Not connected to RabbitMQ")

        for queue_name in ALL_QUEUES:
            queue = await self.channel.declare_queue(queue_name, durable=True)
            # Bind with routing key same as queue name
            await queue.bind(self.exchange, routing_key=queue_name)
            logger.debug("Queue declared and bound", queue=queue_name)

        logger.info("All queues set up")

    async def publish(
        self,
        routing_key: str,
        event: BaseEvent,
        mandatory: bool = False,
    ) -> None:
        """Publish an event to RabbitMQ.

        Args:
            routing_key: Routing key for message
            event: Event to publish
            mandatory: Whether message is mandatory
        """
        if not self.exchange:
            raise RuntimeError("Not connected to RabbitMQ")

        message = Message(
            body=event.model_dump_json().encode(),
            content_type="application/json",
            delivery_mode=DeliveryMode.PERSISTENT,
            message_id=str(event.event_id),
            timestamp=event.timestamp,
        )

        await self.exchange.publish(message, routing_key=routing_key, mandatory=mandatory)
        logger.debug("Message published", routing_key=routing_key, event_type=event.event_type)

    async def subscribe(
        self,
        queue_name: str,
        handler: Callable[[dict[str, Any]], Any],
    ) -> None:
        """Subscribe to a queue with a handler.

        Args:
            queue_name: Queue to subscribe to
            handler: Async function to handle messages
        """
        if not self.channel:
            raise RuntimeError("Not connected to RabbitMQ")

        queue = await self.channel.get_queue(queue_name)

        async def on_message(message: aio_pika.IncomingMessage) -> None:
            async with message.process():
                try:
                    body = json.loads(message.body.decode())
                    logger.debug("Message received", queue=queue_name, event_type=body.get("event_type"))
                    await handler(body)
                except Exception as e:
                    logger.error("Error processing message", error=str(e), queue=queue_name)

                try:
                    from shared.metrics import RABBITMQ_QUEUE_MESSAGES
                    if hasattr(queue, "declaration_result") and queue.declaration_result:
                        RABBITMQ_QUEUE_MESSAGES.labels(queue_name=queue_name).set(queue.declaration_result.message_count)
                except Exception:
                    pass

        await queue.consume(on_message)
        logger.info("Subscribed to queue", queue=queue_name)

    async def close(self) -> None:
        """Close connection."""
        if self.connection:
            await self.connection.close()
            logger.info("RabbitMQ connection closed")


# Singleton instance
_client_instance: Optional[RabbitMQClient] = None


async def get_rabbitmq_client(url: Optional[str] = None) -> RabbitMQClient:
    """Get or create RabbitMQ client instance."""
    global _client_instance
    if _client_instance is None:
        _client_instance = RabbitMQClient(url)
        await _client_instance.connect()
        await _client_instance.setup_queues()
    return _client_instance
