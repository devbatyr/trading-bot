"""RabbitMQ constants."""

# Exchange
EXCHANGE_TRADING = "trading"
EXCHANGE_TYPE = "topic"

# Queues
QUEUE_SIGNAL_CREATED = "signal.created"
QUEUE_SIGNAL_APPROVED = "signal.approved"
QUEUE_SIGNAL_REJECTED = "signal.rejected"
QUEUE_SIGNALS_RESOLVED = "signals.resolved"
QUEUE_TRIGGER_RESOLVE = "trigger.resolve"
QUEUE_TRIGGER_SCAN = "trigger.scan"
QUEUE_TRADE_EXECUTED = "trade.executed"
QUEUE_TRADE_CLOSED = "trade.closed"
QUEUE_POSITION_UPDATE = "position.update"
QUEUE_POSITION_CLOSE = "position.close_request"

# Routing keys
ROUTING_KEY_SIGNAL_CREATED = "signal.created"
ROUTING_KEY_SIGNAL_APPROVED = "signal.approved"
ROUTING_KEY_SIGNAL_REJECTED = "signal.rejected"
ROUTING_KEY_SIGNALS_RESOLVED = "signals.resolved"
ROUTING_KEY_TRIGGER_RESOLVE = "trigger.resolve"
ROUTING_KEY_TRIGGER_SCAN = "trigger.scan"
ROUTING_KEY_TRADE_EXECUTED = "trade.executed"
ROUTING_KEY_TRADE_CLOSED = "trade.closed"
ROUTING_KEY_POSITION_UPDATE = "position.update"
ROUTING_KEY_POSITION_CLOSE = "position.close_request"

# All queues for setup
ALL_QUEUES = [
    QUEUE_SIGNAL_CREATED,
    QUEUE_SIGNAL_APPROVED,
    QUEUE_SIGNAL_REJECTED,
    QUEUE_SIGNALS_RESOLVED,
    QUEUE_TRIGGER_RESOLVE,
    QUEUE_TRIGGER_SCAN,
    QUEUE_TRADE_EXECUTED,
    QUEUE_TRADE_CLOSED,
    QUEUE_POSITION_UPDATE,
    QUEUE_POSITION_CLOSE,
]
