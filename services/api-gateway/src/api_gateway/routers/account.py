"""Account router."""

import asyncio

from fastapi import APIRouter
from pydantic import BaseModel
from typing import Optional

from shared.binance_client import BinanceFuturesClient
from shared.config import get_config
from shared.logger import get_logger

router = APIRouter()
logger = get_logger(__name__)


class AccountStatus(BaseModel):
    asset: str
    wallet_balance: float
    available_balance: float
    unrealized_pnl: float
    margin_balance: float


class TradingSettings(BaseModel):
    dry_run: bool
    risk_per_trade: float
    leverage: int
    max_positions: int
    timeframe: str
    scan_interval_minutes: int


class UpdateSettingsRequest(BaseModel):
    risk_per_trade: Optional[float] = None
    leverage: Optional[int] = None
    max_positions: Optional[int] = None


@router.get("/status", response_model=AccountStatus)
async def get_account_status():
    """Get Binance account status and balance."""
    exchange = BinanceFuturesClient()

    try:
        balance = await asyncio.to_thread(exchange.get_account_balance, "USDT")
        return AccountStatus(
            asset=balance["asset"],
            wallet_balance=balance["wallet_balance"],
            available_balance=balance["available_balance"],
            unrealized_pnl=balance["unrealized_pnl"],
            margin_balance=balance["margin_balance"],
        )
    except Exception as e:
        logger.error("Failed to get account status", error=str(e))
        raise


@router.get("/settings", response_model=TradingSettings)
async def get_settings():
    """Get current trading settings."""
    config = get_config()

    return TradingSettings(
        dry_run=config.dry_run,
        risk_per_trade=config.risk_per_trade,
        leverage=config.leverage,
        max_positions=config.max_positions,
        timeframe=config.timeframe,
        scan_interval_minutes=config.scan_interval_minutes,
    )


@router.put("/settings")
async def update_settings(request: UpdateSettingsRequest):
    """Update trading settings.

    Note: This updates in-memory config. For persistence,
    settings should be stored in database.
    """
    # TODO: Store settings in database
    logger.info("Settings update requested", settings=request.dict())

    return {
        "message": "Settings update not yet implemented",
        "note": "Settings are currently loaded from environment variables",
    }


@router.get("/exchange-info")
async def get_exchange_info():
    """Get Binance exchange information."""
    exchange = BinanceFuturesClient()

    try:
        info = await asyncio.to_thread(exchange.get_exchange_info)
        return {
            "timezone": info.get("timezone"),
            "server_time": info.get("serverTime"),
            "symbols_count": len(info.get("symbols", [])),
        }
    except Exception as e:
        logger.error("Failed to get exchange info", error=str(e))
        raise
