import asyncio
from typing import Optional

import httpx
from binance.client import Client
from binance.enums import *
from binance.exceptions import BinanceAPIException, BinanceOrderException

from shared.config import get_config
from shared.logger import get_logger

logger = get_logger(__name__)


class BinanceFuturesClient:
    """Binance Futures API client."""

    def __init__(self, api_key: Optional[str] = None, api_secret: Optional[str] = None):
        config = get_config()
        self.api_key = api_key or config.binance_api_key
        self.api_secret = api_secret or config.binance_api_secret
        self.testnet = config.binance_testnet

        self.client = Client(
            api_key=self.api_key,
            api_secret=self.api_secret,
            testnet=self.testnet,
        )

        logger.info(
            "Binance client initialized",
            testnet=self.testnet,
            dry_run=config.dry_run,
        )

    def get_account_balance(self, asset: str = "USDT") -> dict:
        """Get account balance for specific asset."""
        config = get_config()
        if config.dry_run and not self.api_key:
            # DRY_RUN without API keys: simulated paper account, no exchange call
            return {
                "asset": asset,
                "wallet_balance": config.paper_balance,
                "available_balance": config.paper_balance,
                "unrealized_pnl": 0.0,
                "margin_balance": config.paper_balance,
            }
        try:
            account = self.client.futures_account()
            for balance in account["assets"]:
                if balance["asset"] == asset:
                    return {
                        "asset": asset,
                        "wallet_balance": float(balance["walletBalance"]),
                        "available_balance": float(balance["availableBalance"]),
                        "unrealized_pnl": float(balance["unrealizedProfit"]),
                        "margin_balance": float(balance["marginBalance"]),
                    }
            return {
                "asset": asset,
                "wallet_balance": 0.0,
                "available_balance": 0.0,
                "unrealized_pnl": 0.0,
                "margin_balance": 0.0,
            }
        except BinanceAPIException as e:
            logger.error("Failed to get account balance", error=str(e))
            raise

    def get_klines(
        self,
        symbol: str,
        interval: str = "15m",
        limit: int = 200,
        start_time: Optional[int] = None,
        end_time: Optional[int] = None,
    ) -> list[dict]:
        """Get klines/candlestick data.

        Returns list of dicts with: open_time, open, high, low, close, volume, close_time
        """
        try:
            klines = self.client.futures_klines(
                symbol=symbol,
                interval=interval,
                limit=limit,
                startTime=start_time,
                endTime=end_time,
            )
            return [
                {
                    "open_time": k[0],
                    "open": float(k[1]),
                    "high": float(k[2]),
                    "low": float(k[3]),
                    "close": float(k[4]),
                    "volume": float(k[5]),
                    "close_time": k[6],
                    "quote_volume": float(k[7]),
                    "trades": k[8],
                    "taker_buy_volume": float(k[9]),
                    "taker_buy_quote_volume": float(k[10]),
                }
                for k in klines
            ]
        except BinanceAPIException as e:
            logger.error("Failed to get klines", symbol=symbol, error=str(e))
            raise

    def get_ticker_price(self, symbol: str) -> float:
        """Get current ticker price."""
        try:
            ticker = self.client.futures_symbol_ticker(symbol=symbol)
            return float(ticker["price"])
        except BinanceAPIException as e:
            logger.error("Failed to get ticker price", symbol=symbol, error=str(e))
            raise

    def get_funding_rate(self, symbol: str) -> dict:
        """Get current funding rate."""
        try:
            funding = self.client.futures_funding_rate(symbol=symbol, limit=1)
            if funding:
                return {
                    "symbol": symbol,
                    "funding_rate": float(funding[0]["fundingRate"]),
                    "funding_time": funding[0]["fundingTime"],
                }
            return {"symbol": symbol, "funding_rate": 0.0, "funding_time": 0}
        except BinanceAPIException as e:
            logger.error("Failed to get funding rate", symbol=symbol, error=str(e))
            raise

    def get_open_interest(self, symbol: str) -> dict:
        """Get open interest statistics."""
        config = get_config()
        if config.dry_run:
            return {
                "symbol": symbol,
                "open_interest": 1000000.0,
                "time": 0,
            }
        try:
            oi = self.client.futures_open_interest(symbol=symbol)
            return {
                "symbol": symbol,
                "open_interest": float(oi["openInterest"]),
                "time": oi["time"],
            }
        except BinanceAPIException as e:
            logger.error("Failed to get open interest", symbol=symbol, error=str(e))
            raise

    def get_liquidation_orders(
        self,
        symbol: Optional[str] = None,
        start_time: Optional[int] = None,
        end_time: Optional[int] = None,
    ) -> list[dict]:
        """Get liquidation orders."""
        config = get_config()
        if config.dry_run:
            return []
        try:
            params = {}
            if symbol:
                params["symbol"] = symbol
            if start_time:
                params["startTime"] = start_time
            if end_time:
                params["endTime"] = end_time

            orders = self.client.futures_liquidation_orders(**params)
            return [
                {
                    "symbol": o["symbol"],
                    "price": float(o["price"]),
                    "quantity": float(o["qty"]),
                    "side": o["side"],
                    "time": o["time"],
                }
                for o in orders
            ]
        except BinanceAPIException as e:
            logger.error("Failed to get liquidation orders", error=str(e))
            raise

    def get_exchange_info(self) -> dict:
        """Get exchange information including symbols."""
        try:
            return self.client.futures_exchange_info()
        except BinanceAPIException as e:
            logger.error("Failed to get exchange info", error=str(e))
            raise

    def set_leverage(self, symbol: str, leverage: int) -> dict:
        """Set leverage for symbol."""
        if get_config().dry_run:
            logger.info("DRY RUN: set leverage", symbol=symbol, leverage=leverage)
            return {"symbol": symbol, "leverage": leverage}
        try:
            result = self.client.futures_change_leverage(
                symbol=symbol,
                leverage=leverage,
            )
            logger.info("Leverage set", symbol=symbol, leverage=leverage)
            return result
        except BinanceAPIException as e:
            logger.error("Failed to set leverage", symbol=symbol, error=str(e))
            raise

    def place_market_order(
        self,
        symbol: str,
        side: str,  # BUY or SELL
        quantity: float,
        reduce_only: bool = False,
    ) -> dict:
        """Place a market order."""
        config = get_config()

        if config.dry_run:
            logger.info(
                "DRY RUN: Market order",
                symbol=symbol,
                side=side,
                quantity=quantity,
            )
            return {
                "orderId": "dry-run",
                "status": "FILLED",
                "symbol": symbol,
                "side": side,
                "executedQty": quantity,
            }

        try:
            order = self.client.futures_create_order(
                symbol=symbol,
                side=side,
                type=ORDER_TYPE_MARKET,
                quantity=quantity,
                reduceOnly=reduce_only,
            )
            logger.info(
                "Market order placed",
                symbol=symbol,
                side=side,
                quantity=quantity,
                order_id=order["orderId"],
            )
            return order
        except (BinanceAPIException, BinanceOrderException) as e:
            logger.error("Failed to place market order", symbol=symbol, error=str(e))
            raise

    def place_stop_loss_order(
        self,
        symbol: str,
        side: str,
        quantity: float,
        stop_price: float,
    ) -> dict:
        """Place a stop-loss order."""
        config = get_config()

        if config.dry_run:
            logger.info(
                "DRY RUN: Stop loss order",
                symbol=symbol,
                side=side,
                stop_price=stop_price,
            )
            return {
                "orderId": "dry-run-sl",
                "status": "NEW",
                "symbol": symbol,
                "type": "STOP_MARKET",
            }

        try:
            order = self.client.futures_create_order(
                symbol=symbol,
                side=side,
                type="STOP_MARKET",
                quantity=quantity,
                stopPrice=stop_price,
                closePosition=True,
            )
            logger.info(
                "Stop loss order placed",
                symbol=symbol,
                side=side,
                stop_price=stop_price,
                order_id=order["orderId"],
            )
            return order
        except (BinanceAPIException, BinanceOrderException) as e:
            logger.error("Failed to place stop loss", symbol=symbol, error=str(e))
            raise

    def place_take_profit_order(
        self,
        symbol: str,
        side: str,
        quantity: float,
        stop_price: float,
    ) -> dict:
        """Place a take-profit order."""
        config = get_config()

        if config.dry_run:
            logger.info(
                "DRY RUN: Take profit order",
                symbol=symbol,
                side=side,
                stop_price=stop_price,
            )
            return {
                "orderId": "dry-run-tp",
                "status": "NEW",
                "symbol": symbol,
                "type": "TAKE_PROFIT_MARKET",
            }

        try:
            order = self.client.futures_create_order(
                symbol=symbol,
                side=side,
                type="TAKE_PROFIT_MARKET",
                quantity=quantity,
                stopPrice=stop_price,
                closePosition=True,
            )
            logger.info(
                "Take profit order placed",
                symbol=symbol,
                side=side,
                stop_price=stop_price,
                order_id=order["orderId"],
            )
            return order
        except (BinanceAPIException, BinanceOrderException) as e:
            logger.error("Failed to place take profit", symbol=symbol, error=str(e))
            raise

    def cancel_order(self, symbol: str, order_id: str) -> dict:
        """Cancel an order."""
        try:
            result = self.client.futures_cancel_order(
                symbol=symbol,
                orderId=order_id,
            )
            logger.info("Order cancelled", symbol=symbol, order_id=order_id)
            return result
        except BinanceAPIException as e:
            logger.error("Failed to cancel order", symbol=symbol, error=str(e))
            raise

    def get_position(self, symbol: str) -> Optional[dict]:
        """Get current position for symbol."""
        try:
            positions = self.client.futures_position_information(symbol=symbol)
            for pos in positions:
                if pos["symbol"] == symbol:
                    amt = float(pos["positionAmt"])
                    if abs(amt) > 0:
                        return {
                            "symbol": symbol,
                            "position_amount": amt,
                            "entry_price": float(pos["entryPrice"]),
                            "unrealized_pnl": float(pos["unRealizedProfit"]),
                            "liquidation_price": float(pos["liquidationPrice"]),
                            "leverage": int(pos["leverage"]),
                        }
            return None
        except BinanceAPIException as e:
            logger.error("Failed to get position", symbol=symbol, error=str(e))
            raise

    def close_position(self, symbol: str) -> dict:
        """Close position for symbol."""
        position = self.get_position(symbol)
        if not position:
            raise ValueError(f"No open position for {symbol}")

        side = SIDE_SELL if position["position_amount"] > 0 else SIDE_BUY
        quantity = abs(position["position_amount"])

        return self.place_market_order(
            symbol=symbol,
            side=side,
            quantity=quantity,
            reduce_only=True,
        )


class AsyncBinanceFuturesClient:
    """Non-blocking asynchronous Binance Futures API client using httpx."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        api_secret: Optional[str] = None,
        max_concurrency: int = 15,
        timeout: float = 10.0,
    ):
        config = get_config()
        self.api_key = api_key or config.binance_api_key
        self.api_secret = api_secret or config.binance_api_secret
        self.testnet = config.binance_testnet
        self.dry_run = config.dry_run

        self.base_url = (
            "https://testnet.binancefuture.com"
            if self.testnet
            else "https://fapi.binance.com"
        )
        self.semaphore = asyncio.Semaphore(max_concurrency)
        headers = {
            "X-MBX-APIKEY": self.api_key,
            "User-Agent": "TradingPlatform/1.0",
        }
        self.client = httpx.AsyncClient(
            base_url=self.base_url,
            headers=headers,
            timeout=timeout,
            limits=httpx.Limits(max_keepalive_connections=20, max_connections=50),
        )

    async def close(self) -> None:
        """Close client session."""
        await self.client.aclose()

    async def get_exchange_info(self) -> dict:
        """Get exchange info asynchronously."""
        async with self.semaphore:
            r = await self.client.get("/fapi/v1/exchangeInfo")
            r.raise_for_status()
            return r.json()

    async def get_24hr_tickers(self) -> list[dict]:
        """Get all 24hr tickers in a single non-blocking call."""
        async with self.semaphore:
            r = await self.client.get("/fapi/v1/ticker/24hr")
            r.raise_for_status()
            return r.json()

    async def get_klines(
        self,
        symbol: str,
        interval: str = "15m",
        limit: int = 200,
        start_time: Optional[int] = None,
        end_time: Optional[int] = None,
    ) -> list[dict]:
        """Get candlestick data asynchronously."""
        params = {"symbol": symbol, "interval": interval, "limit": limit}
        if start_time:
            params["startTime"] = start_time
        if end_time:
            params["endTime"] = end_time

        async with self.semaphore:
            r = await self.client.get("/fapi/v1/klines", params=params)
            r.raise_for_status()
            klines = r.json()

        return [
            {
                "open_time": k[0],
                "open": float(k[1]),
                "high": float(k[2]),
                "low": float(k[3]),
                "close": float(k[4]),
                "volume": float(k[5]),
                "close_time": k[6],
                "quote_volume": float(k[7]),
                "trades": k[8],
                "taker_buy_volume": float(k[9]),
                "taker_buy_quote_volume": float(k[10]),
            }
            for k in klines
        ]

    async def get_klines_paged(
        self,
        symbol: str,
        interval: str,
        total: int,
        end_time: Optional[int] = None,
    ) -> list[dict]:
        """Last ``total`` candles (ascending), fetched in pages of <= 1500 (the endpoint maximum)."""
        out: list[dict] = []
        cursor = end_time
        while len(out) < total:
            need = min(1500, total - len(out))
            page = await self.get_klines(symbol, interval, limit=need, end_time=cursor)
            if not page:
                break
            out = page + out
            cursor = page[0]["open_time"] - 1
            if len(page) < need:
                break  # the exchange has no older data
        return out[-total:]

    async def get_open_interest_hist(self, symbol: str, period: str = "15m", limit: int = 30) -> list[dict]:
        """Open-interest history (``sumOpenInterest``), ascending. Binance keeps ~30 days."""
        async with self.semaphore:
            r = await self.client.get(
                "/futures/data/openInterestHist", params={"symbol": symbol, "period": period, "limit": limit}
            )
            r.raise_for_status()
            return [
                {"timestamp": int(x["timestamp"]), "open_interest": float(x["sumOpenInterest"])} for x in r.json()
            ]

    async def get_funding_rate(self, symbol: str) -> dict:
        """Get current funding rate asynchronously."""
        async with self.semaphore:
            r = await self.client.get("/fapi/v1/premiumIndex", params={"symbol": symbol})
            r.raise_for_status()
            data = r.json()
            return {
                "symbol": symbol,
                "funding_rate": float(data.get("lastFundingRate", 0.0)),
                "funding_time": data.get("nextFundingTime"),
            }

    async def get_open_interest(self, symbol: str) -> dict:
        """Get open interest asynchronously."""
        try:
            async with self.semaphore:
                r = await self.client.get("/fapi/v1/openInterest", params={"symbol": symbol})
                if r.status_code == 200:
                    data = r.json()
                    return {
                        "symbol": symbol,
                        "open_interest": float(data.get("openInterest", 0.0)),
                    }
        except Exception:
            pass
        return {"symbol": symbol, "open_interest": 0.0}

    async def get_ticker_price(self, symbol: str) -> float:
        """Get ticker price asynchronously."""
        async with self.semaphore:
            r = await self.client.get("/fapi/v1/ticker/price", params={"symbol": symbol})
            r.raise_for_status()
            return float(r.json().get("price", 0.0))

    async def get_liquidation_orders(
        self,
        symbol: Optional[str] = None,
        start_time: Optional[int] = None,
        end_time: Optional[int] = None,
        limit: int = 50,
    ) -> list[dict]:
        """Get recent liquidation orders asynchronously."""
        if self.dry_run:
            return []
        params = {"limit": limit}
        if symbol:
            params["symbol"] = symbol
        if start_time:
            params["startTime"] = start_time
        if end_time:
            params["endTime"] = end_time

        try:
            async with self.semaphore:
                r = await self.client.get("/fapi/v1/allForceOrders", params=params)
                if r.status_code == 200:
                    data = r.json()
                    return [
                        {
                            "symbol": o.get("symbol"),
                            "price": float(o.get("price", 0.0)),
                            "quantity": float(o.get("origQty", o.get("qty", 0.0))),
                            "side": o.get("side", ""),
                            "time": o.get("time"),
                        }
                        for o in data
                    ]
        except Exception:
            pass
        return []

