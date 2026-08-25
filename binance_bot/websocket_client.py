"""WebSocket client for real-time Binance data."""

import json
import threading
import time
from typing import Callable, Dict, Optional, Set

import websocket

from binance_bot.core.config import get_config
from binance_bot.core.logger import logger


class BinanceWebSocketClient:
    """WebSocket client for real-time price and trade data."""

    # Binance WebSocket endpoints
    FUTURES_WS_URL = "wss://fstream.binance.com/ws"
    FUTURES_STREAM_URL = "wss://fstream.binance.com/stream"

    def __init__(self):
        """Initialize WebSocket client."""
        self.config = get_config()
        self.ws: Optional[websocket.WebSocketApp] = None
        self.ws_thread: Optional[threading.Thread] = None
        self.subscribed_symbols: Set[str] = set()
        self.price_callbacks: Dict[str, Callable] = {}
        self.running = False
        self.reconnect_delay = 5  # seconds

        # Price cache for subscribed symbols
        self.price_cache: Dict[str, float] = {}
        self.last_update: Dict[str, float] = {}

    def connect(self):
        """Connect to WebSocket."""
        if self.ws and self.ws.sock and self.ws.sock.connected:
            logger.warning("WebSocket already connected")
            return

        self.running = True
        self.ws = websocket.WebSocketApp(
            self.FUTURES_STREAM_URL,
            on_open=self._on_open,
            on_message=self._on_message,
            on_error=self._on_error,
            on_close=self._on_close,
        )

        self.ws_thread = threading.Thread(target=self._run_websocket)
        self.ws_thread.daemon = True
        self.ws_thread.start()

        logger.info("WebSocket client started")

    def _run_websocket(self):
        """Run WebSocket connection with auto-reconnect."""
        while self.running:
            try:
                self.ws.run_forever()
                if self.running:
                    logger.warning(f"WebSocket disconnected, reconnecting in {self.reconnect_delay}s")
                    time.sleep(self.reconnect_delay)
                    self.reconnect_delay = min(self.reconnect_delay * 2, 60)  # Max 60s
            except Exception as e:
                logger.error("WebSocket error", error=str(e))
                time.sleep(self.reconnect_delay)

    def disconnect(self):
        """Disconnect from WebSocket."""
        self.running = False
        if self.ws:
            self.ws.close()
        if self.ws_thread:
            self.ws_thread.join(timeout=5)
        logger.info("WebSocket client stopped")

    def subscribe_klines(self, symbol: str, interval: str = "1m"):
        """Subscribe to kline/candlestick stream."""
        symbol_lower = symbol.lower()
        stream_name = f"{symbol_lower}@kline_{interval}"
        self._subscribe_stream(stream_name)
        self.subscribed_symbols.add(symbol)

    def subscribe_ticker(self, symbol: str, callback: Optional[Callable] = None):
        """Subscribe to ticker/price updates."""
        symbol_lower = symbol.lower()
        stream_name = f"{symbol_lower}@ticker"
        self._subscribe_stream(stream_name)
        self.subscribed_symbols.add(symbol)

        if callback:
            self.price_callbacks[symbol] = callback

    def subscribe_book_ticker(self, symbol: str):
        """Subscribe to best bid/ask updates."""
        symbol_lower = symbol.lower()
        stream_name = f"{symbol_lower}@bookTicker"
        self._subscribe_stream(stream_name)
        self.subscribed_symbols.add(symbol)

    def subscribe_agg_trades(self, symbol: str):
        """Subscribe to aggregated trades."""
        symbol_lower = symbol.lower()
        stream_name = f"{symbol_lower}@aggTrade"
        self._subscribe_stream(stream_name)
        self.subscribed_symbols.add(symbol)

    def _subscribe_stream(self, stream_name: str):
        """Send subscription message."""
        if self.ws and self.ws.sock and self.ws.sock.connected:
            subscribe_msg = {
                "method": "SUBSCRIBE",
                "params": [stream_name],
                "id": int(time.time() * 1000)
            }
            self.ws.send(json.dumps(subscribe_msg))
            logger.info("Subscribed to stream", stream=stream_name)

    def unsubscribe(self, symbol: str):
        """Unsubscribe from all streams for a symbol."""
        symbol_lower = symbol.lower()
        streams = [
            f"{symbol_lower}@ticker",
            f"{symbol_lower}@bookTicker",
            f"{symbol_lower}@aggTrade",
        ]

        if self.ws and self.ws.sock and self.ws.sock.connected:
            unsubscribe_msg = {
                "method": "UNSUBSCRIBE",
                "params": streams,
                "id": int(time.time() * 1000)
            }
            self.ws.send(json.dumps(unsubscribe_msg))

        self.subscribed_symbols.discard(symbol)
        self.price_callbacks.pop(symbol, None)

    def _on_open(self, ws):
        """Handle WebSocket open."""
        logger.info("WebSocket connected")
        self.reconnect_delay = 5  # Reset delay

        # Resubscribe to previous streams
        for symbol in self.subscribed_symbols:
            self.subscribe_ticker(symbol)

    def _on_message(self, ws, message):
        """Handle incoming message."""
        try:
            data = json.loads(message)

            # Handle stream data
            if "stream" in data:
                stream = data["stream"]
                payload = data["data"]

                if "@ticker" in stream:
                    self._handle_ticker(payload)
                elif "@bookTicker" in stream:
                    self._handle_book_ticker(payload)
                elif "@aggTrade" in stream:
                    self._handle_agg_trade(payload)
                elif "@kline" in stream:
                    self._handle_kline(payload)

            # Handle subscription response
            elif "id" in data:
                logger.debug("Subscription response", data=data)

        except Exception as e:
            logger.error("Error processing message", error=str(e))

    def _on_error(self, ws, error):
        """Handle WebSocket error."""
        logger.error("WebSocket error", error=str(error))

    def _on_close(self, ws, close_status_code, close_msg):
        """Handle WebSocket close."""
        logger.warning("WebSocket closed", code=close_status_code, msg=close_msg)

    def _handle_ticker(self, data: Dict):
        """Handle ticker update."""
        symbol = data.get("s", "").upper()
        price = float(data.get("c", 0))  # Current price

        self.price_cache[symbol] = price
        self.last_update[symbol] = time.time()

        # Trigger callback if registered
        if symbol in self.price_callbacks:
            try:
                self.price_callbacks[symbol](symbol, price)
            except Exception as e:
                logger.error("Price callback error", error=str(e))

    def _handle_book_ticker(self, data: Dict):
        """Handle book ticker update."""
        symbol = data.get("s", "").upper()
        bid = float(data.get("b", 0))
        ask = float(data.get("a", 0))

        # Use mid price
        if bid > 0 and ask > 0:
            mid = (bid + ask) / 2
            self.price_cache[symbol] = mid
            self.last_update[symbol] = time.time()

    def _handle_agg_trade(self, data: Dict):
        """Handle aggregated trade."""
        symbol = data.get("s", "").upper()
        price = float(data.get("p", 0))
        quantity = float(data.get("q", 0))
        is_buyer_maker = data.get("m", False)

        self.price_cache[symbol] = price
        self.last_update[symbol] = time.time()

    def _handle_kline(self, data: Dict):
        """Handle kline/candlestick update."""
        kline = data.get("k", {})
        symbol = data.get("s", "").upper()

        if kline.get("x", False):  # Candle closed
            logger.debug("Candle closed", symbol=symbol, close=kline.get("c"))

    def get_price(self, symbol: str) -> Optional[float]:
        """Get cached price for symbol."""
        symbol = symbol.upper()

        # Check if price is stale (older than 60 seconds)
        last_update = self.last_update.get(symbol, 0)
        if time.time() - last_update > 60:
            return None

        return self.price_cache.get(symbol)

    def is_connected(self) -> bool:
        """Check if WebSocket is connected."""
        return self.ws is not None and self.ws.sock is not None and self.ws.sock.connected

    def get_subscribed_symbols(self) -> Set[str]:
        """Get list of subscribed symbols."""
        return self.subscribed_symbols.copy()


# Singleton instance
_ws_client: Optional[BinanceWebSocketClient] = None


def get_websocket_client() -> BinanceWebSocketClient:
    """Get or create WebSocket client instance."""
    global _ws_client
    if _ws_client is None:
        _ws_client = BinanceWebSocketClient()
    return _ws_client
