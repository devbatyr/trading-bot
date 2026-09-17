"""Binance WebSocket client."""

import json
import threading
import time
from typing import Optional

import redis
import websocket

from shared.config import get_config
from shared.logger import get_logger

logger = get_logger(__name__)


class BinanceWebSocketClient:
    """WebSocket client for Binance real-time data."""

    def __init__(self):
        self.config = get_config()
        self.ws: Optional[websocket.WebSocketApp] = None
        self.ws_thread: Optional[threading.Thread] = None
        self.subscribed_symbols: set[str] = set()
        self.running = False
        self.reconnect_delay = 1
        self.max_reconnect_delay = 60
        self._lock = threading.Lock()

        # Redis for caching
        self.redis_client = redis.from_url(self.config.redis_url, decode_responses=True)
        self._is_reconnecting = False

    def _on_message(self, ws, message):
        """Handle incoming message."""
        try:
            msg = json.loads(message)
            # Binance combined stream wraps data inside {"stream": "...", "data": {...}}
            data = msg.get("data", msg) if isinstance(msg, dict) else {}

            # Handle ticker data (both 24hrTicker event or payload with symbol & close price)
            event_type = data.get("e")
            if event_type in ("24hrTicker", "ticker") or ("s" in data and "c" in data):
                symbol = data.get("s")
                if symbol:
                    price = float(data.get("c", 0))

                    # Store in Redis with 60s TTL
                    self.redis_client.setex(
                        f"price:{symbol.upper()}",
                        60,
                        json.dumps({
                            "price": price,
                            "timestamp": time.time(),
                        })
                    )

        except Exception as e:
            logger.error("Error processing message", error=str(e))

    def _on_error(self, ws, error):
        """Handle error."""
        logger.error("WebSocket error", error=str(error))

    def _on_close(self, ws, close_status_code, close_msg):
        """Handle connection close."""
        logger.warning(
            "WebSocket closed",
            code=close_status_code,
            msg=close_msg,
        )

        if self.running and not self._is_reconnecting:
            time.sleep(self.reconnect_delay)
            self.reconnect_delay = min(self.reconnect_delay * 2, self.max_reconnect_delay)
            self._connect()

    def _on_open(self, ws):
        """Handle connection open."""
        logger.info("WebSocket connected")
        self.reconnect_delay = 1
        self._is_reconnecting = False

        # Resubscribe to symbols
        with self._lock:
            for symbol in self.subscribed_symbols:
                self._subscribe_symbol(symbol)

    def _connect(self):
        """Connect to WebSocket."""
        if not self.subscribed_symbols:
            logger.warning("No symbols to subscribe")
            return

        self._is_reconnecting = False

        # Build stream names
        streams = [f"{s.lower()}@ticker" for s in sorted(self.subscribed_symbols)]
        stream_path = "/".join(streams)

        # stream.binance.com:9443 provides real-time tickers with 100% uptime and no regional geo-blocks
        if self.config.binance_testnet:
            ws_url = f"wss://stream.binancefuture.com/stream?streams={stream_path}"
        else:
            ws_url = f"wss://stream.binance.com:9443/stream?streams={stream_path}"

        self.ws = websocket.WebSocketApp(
            ws_url,
            on_open=self._on_open,
            on_message=self._on_message,
            on_error=self._on_error,
            on_close=self._on_close,
        )

        self.ws_thread = threading.Thread(target=self.ws.run_forever)
        self.ws_thread.daemon = True
        self.ws_thread.start()

    def _subscribe_symbol(self, symbol: str):
        """Subscribe to symbol (called when connection is open)."""
        # For combined streams, subscriptions are handled via URL
        pass

    def subscribe(self, symbol: str):
        """Subscribe to symbol."""
        with self._lock:
            symbol = symbol.upper()
            if symbol in self.subscribed_symbols:
                return

            self.subscribed_symbols.add(symbol)
            logger.info("Subscribed to symbol", symbol=symbol)

            # Reconnect to update subscriptions
            if self.running:
                self.disconnect()
                self._connect()

    def unsubscribe(self, symbol: str):
        """Unsubscribe from symbol."""
        with self._lock:
            symbol = symbol.upper()
            if symbol not in self.subscribed_symbols:
                return

            self.subscribed_symbols.remove(symbol)
            logger.info("Unsubscribed from symbol", symbol=symbol)

            # Reconnect to update subscriptions
            if self.running:
                self.disconnect()
                self._connect()

    def connect(self):
        """Start connection."""
        self.running = True
        self._connect()

    def disconnect(self):
        """Disconnect."""
        self._is_reconnecting = True
        if self.ws:
            try:
                self.ws.close()
            except Exception:
                pass
            self.ws = None

    def get_price(self, symbol: str) -> Optional[float]:
        """Get cached price for symbol."""
        try:
            data = self.redis_client.get(f"price:{symbol.upper()}")
            if data:
                parsed = json.loads(data)
                return parsed.get("price")
            return None
        except Exception as e:
            logger.error("Failed to get price", symbol=symbol, error=str(e))
            return None

    def is_connected(self) -> bool:
        """Check if connected."""
        return self.ws is not None and self.ws.sock is not None
