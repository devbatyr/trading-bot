"""WebSocket service entry point."""

from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from shared.config import get_config
from shared.logger import get_logger, setup_logging

from websocket_service.client import BinanceWebSocketClient

logger = get_logger(__name__)

# Global client
ws_client: Optional[BinanceWebSocketClient] = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan handler."""
    global ws_client

    # Startup
    config = get_config()
    setup_logging(level=config.log_level, json_format=config.json_logs)

    ws_client = BinanceWebSocketClient()
    # Subscribe to common pairs by default
    default_symbols = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    for symbol in default_symbols:
        ws_client.subscribed_symbols.add(symbol)

    ws_client.connect()

    logger.info("WebSocket service started", subscribed=default_symbols)

    yield

    # Shutdown
    ws_client.disconnect()
    logger.info("WebSocket service stopped")


app = FastAPI(
    title="WebSocket Service",
    description="Real-time price feed service",
    version="0.1.0",
    lifespan=lifespan,
)


class PriceResponse(BaseModel):
    symbol: str
    price: Optional[float]
    timestamp: Optional[float]


class SubscribeRequest(BaseModel):
    symbol: str


@app.get("/health")
async def health_check():
    """Health check endpoint."""
    return {
        "status": "healthy",
        "connected": ws_client.is_connected() if ws_client else False,
        "subscribed_symbols": list(ws_client.subscribed_symbols) if ws_client else [],
    }


@app.get("/price/{symbol}", response_model=PriceResponse)
async def get_price(symbol: str):
    """Get current price for symbol."""
    if not ws_client:
        raise HTTPException(status_code=503, detail="Service not ready")

    price = ws_client.get_price(symbol)

    return PriceResponse(
        symbol=symbol.upper(),
        price=price,
        timestamp=price is not None,
    )


@app.post("/subscribe")
async def subscribe(request: SubscribeRequest):
    """Subscribe to symbol."""
    if not ws_client:
        raise HTTPException(status_code=503, detail="Service not ready")

    ws_client.subscribe(request.symbol)

    return {
        "success": True,
        "symbol": request.symbol.upper(),
        "subscribed_symbols": list(ws_client.subscribed_symbols),
    }


@app.post("/unsubscribe")
async def unsubscribe(request: SubscribeRequest):
    """Unsubscribe from symbol."""
    if not ws_client:
        raise HTTPException(status_code=503, detail="Service not ready")

    ws_client.unsubscribe(request.symbol)

    return {
        "success": True,
        "symbol": request.symbol.upper(),
        "subscribed_symbols": list(ws_client.subscribed_symbols),
    }


if __name__ == "__main__":
    import uvicorn

    config = get_config()
    uvicorn.run(
        "websocket_service.main:app",
        host="0.0.0.0",
        port=8001,
        reload=True,
    )
