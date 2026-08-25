"""Binance Futures exchange client wrapper."""

import time
from decimal import Decimal, ROUND_DOWN
from typing import Dict, List, Optional, Tuple

from binance.client import Client
from binance.exceptions import BinanceAPIException, BinanceOrderException

from binance_bot.core.config import get_config
from binance_bot.core.logger import logger


class BinanceFuturesClient:
    """Wrapper for Binance Futures API."""

    def __init__(self):
        """Initialize Binance client."""
        config = get_config()

        self.client = Client(
            api_key=config.binance_api_key,
            api_secret=config.binance_api_secret,
            testnet=config.binance_testnet,
        )
        self.dry_run = config.dry_run
        self.leverage = config.leverage

        logger.info(
            "Binance client initialized",
            testnet=config.binance_testnet,
            dry_run=config.dry_run,
        )

    def get_account_balance(self, asset: str = "USDT") -> Dict:
        """Get account balance for specific asset."""
        try:
            account = self.client.futures_account()
            for balance in account["assets"]:
                if balance["asset"] == asset:
                    return {
                        "asset": asset,
                        "wallet_balance": float(balance["walletBalance"]),
                        "available_balance": float(balance["availableBalance"]),
                        "margin_balance": float(balance["marginBalance"]),
                        "unrealized_pnl": float(balance["unrealizedProfit"]),
                    }
            return {"asset": asset, "wallet_balance": 0.0, "available_balance": 0.0}
        except BinanceAPIException as e:
            logger.error("Failed to get account balance", error=str(e))
            raise

    def get_symbol_info(self, symbol: str) -> Dict:
        """Get symbol information including precision and filters."""
        try:
            info = self.client.futures_exchange_info()
            for s in info["symbols"]:
                if s["symbol"] == symbol.upper():
                    # Ищем фильтры по типу — порядок в массиве filters не гарантирован
                    def find(filter_type: str) -> Dict:
                        for f in s["filters"]:
                            if f["filterType"] == filter_type:
                                return f
                        return {}

                    lot = find("LOT_SIZE")
                    notional = find("MIN_NOTIONAL")
                    return {
                        "symbol": s["symbol"],
                        "base_asset": s["baseAsset"],
                        "quote_asset": s["quoteAsset"],
                        "price_precision": s["pricePrecision"],
                        "quantity_precision": s["quantityPrecision"],
                        "min_quantity": float(lot.get("minQty", 0)),
                        "max_quantity": float(lot.get("maxQty", 0)),
                        "step_size": float(lot.get("stepSize", 0)),
                        "min_notional": float(notional.get("notional", 0)),
                    }
            raise ValueError(f"Symbol {symbol} not found")
        except Exception as e:
            logger.error("Failed to get symbol info", symbol=symbol, error=str(e))
            raise

    def set_leverage(self, symbol: str, leverage: int) -> Dict:
        """Set leverage for a symbol."""
        try:
            if self.dry_run:
                logger.info("DRY RUN: Would set leverage", symbol=symbol, leverage=leverage)
                return {"symbol": symbol, "leverage": leverage}

            result = self.client.futures_change_leverage(
                symbol=symbol.upper(),
                leverage=leverage,
            )
            logger.info("Leverage set", symbol=symbol, leverage=leverage)
            return result
        except BinanceAPIException as e:
            logger.error("Failed to set leverage", symbol=symbol, error=str(e))
            raise

    def get_klines(
        self,
        symbol: str,
        interval: str = "15m",
        limit: int = 100,
        start_time: Optional[int] = None,
        end_time: Optional[int] = None,
    ) -> List[Dict]:
        """Get historical klines/candlestick data."""
        try:
            klines = self.client.futures_klines(
                symbol=symbol.upper(),
                interval=interval,
                limit=limit,
                startTime=start_time,
                endTime=end_time,
            )

            return [
                {
                    "timestamp": k[0],
                    "open": float(k[1]),
                    "high": float(k[2]),
                    "low": float(k[3]),
                    "close": float(k[4]),
                    "volume": float(k[5]),
                    "close_time": k[6],
                    "quote_volume": float(k[7]),
                    "trades": k[8],
                }
                for k in klines
            ]
        except BinanceAPIException as e:
            logger.error("Failed to get klines", symbol=symbol, error=str(e))
            raise

    def get_ticker_price(self, symbol: str) -> float:
        """Get current ticker price."""
        try:
            ticker = self.client.futures_symbol_ticker(symbol=symbol.upper())
            return float(ticker["price"])
        except BinanceAPIException as e:
            logger.error("Failed to get ticker price", symbol=symbol, error=str(e))
            raise

    def get_24h_volumes(self) -> Dict[str, float]:
        """Get 24h quote volumes for all futures symbols.

        Returns {symbol: quote_volume_usd}. One API call for whole market.
        """
        try:
            tickers = self.client.futures_ticker()
            return {
                t["symbol"]: float(t["quoteVolume"])
                for t in tickers
                if t["symbol"].endswith("USDT")
            }
        except BinanceAPIException as e:
            logger.error("Failed to get 24h volumes", error=str(e))
            return {}

    def get_funding_rate(self, symbol: str) -> Dict:
        """Get latest funding rate for a symbol."""
        try:
            rates = self.client.futures_funding_rate(
                symbol=symbol.upper(),
                limit=1,
            )
            if rates:
                rate = float(rates[0]["fundingRate"])
                # Annualized: rate * 3 (per day) * 365
                annualized = rate * 3 * 365
                return {
                    "symbol": symbol.upper(),
                    "rate": rate,
                    "annualized": annualized,
                    "timestamp": rates[0]["fundingTime"],
                }
            return {"symbol": symbol.upper(), "rate": 0.0, "annualized": 0.0, "timestamp": 0}
        except BinanceAPIException as e:
            logger.error("Failed to get funding rate", symbol=symbol, error=str(e))
            return {"symbol": symbol.upper(), "rate": 0.0, "annualized": 0.0, "timestamp": 0}

    def get_open_interest(self, symbol: str) -> Dict:
        """Get open interest for a symbol."""
        try:
            oi = self.client.futures_open_interest(symbol=symbol.upper())
            return {
                "symbol": symbol.upper(),
                "open_interest": float(oi["openInterest"]),
                "quote_volume": float(oi.get("quoteVolume", 0)),
                "timestamp": oi["time"],
            }
        except BinanceAPIException as e:
            logger.error("Failed to get open interest", symbol=symbol, error=str(e))
            return {"symbol": symbol.upper(), "open_interest": 0.0, "quote_volume": 0.0, "timestamp": 0}

    def get_liquidation_orders(
        self,
        symbol: str,
        limit: int = 100,
        start_time: Optional[int] = None,
        end_time: Optional[int] = None,
    ) -> List[Dict]:
        """Get liquidation orders for a symbol."""
        try:
            orders = self.client.futures_liquidation_orders(
                symbol=symbol.upper(),
                limit=limit,
                startTime=start_time,
                endTime=end_time,
            )
            return [
                {
                    "symbol": o["symbol"],
                    "price": float(o["price"]),
                    "quantity": float(o["qty"]),
                    "side": o["side"],  # BUY (short liquidation) or SELL (long liquidation)
                    "value_usd": float(o["price"]) * float(o["qty"]),
                    "timestamp": o["time"],
                }
                for o in orders
            ]
        except BinanceAPIException as e:
            logger.error("Failed to get liquidation orders", symbol=symbol, error=str(e))
            return []

    def get_liquidation_heatmap(
        self,
        symbol: str,
        hours: int = 4,
        granularity: int = 100,
    ) -> Dict[str, float]:
        """Build a liquidation heatmap for price levels.

        Returns a dict mapping price levels to liquidation volume.
        Higher values indicate clusters of liquidations.
        """
        end_ms = int(time.time() * 1000)
        start_ms = end_ms - (hours * 60 * 60 * 1000)

        try:
            orders = self.get_liquidation_orders(symbol, limit=1000, start_time=start_ms, end_time=end_ms)
            if not orders:
                return {}

            # Group by price levels (rounded to nearest granularity)
            heatmap = {}
            for order in orders:
                price = order["price"]
                rounded_price = round(price / granularity) * granularity
                if rounded_price not in heatmap:
                    heatmap[rounded_price] = 0.0
                heatmap[rounded_price] += order["value_usd"]

            return dict(sorted(heatmap.items(), key=lambda x: x[1], reverse=True)[:10])
        except Exception as e:
            logger.error("Failed to build liquidation heatmap", symbol=symbol, error=str(e))
            return {}

    def get_klines_for_timeframes(
        self,
        symbol: str,
        timeframes: List[str] = None,
        limit: int = 100,
    ) -> Dict[str, List[Dict]]:
        """Get klines for multiple timeframes in one call."""
        if timeframes is None:
            timeframes = ["15m", "1h", "4h"]

        result = {}
        for tf in timeframes:
            try:
                result[tf] = self.get_klines(symbol, interval=tf, limit=limit)
            except Exception as e:
                logger.error("Failed to get klines", symbol=symbol, timeframe=tf, error=str(e))
                result[tf] = []
        return result

    def get_orderbook(self, symbol: str, limit: int = 100) -> Dict:
        """Get order book for a symbol."""
        try:
            depth = self.client.futures_order_book(
                symbol=symbol.upper(),
                limit=limit,
            )
            return {
                "symbol": symbol,
                "bids": [[float(b[0]), float(b[1])] for b in depth["bids"]],
                "asks": [[float(a[0]), float(a[1])] for a in depth["asks"]],
                "timestamp": depth["T"],
            }
        except BinanceAPIException as e:
            logger.error("Failed to get orderbook", symbol=symbol, error=str(e))
            raise

    def get_open_positions(self, symbol: Optional[str] = None) -> List[Dict]:
        """Get open futures positions."""
        try:
            positions = self.client.futures_position_information()
            result = []

            for pos in positions:
                if symbol and pos["symbol"] != symbol.upper():
                    continue

                position_amt = float(pos["positionAmt"])
                if position_amt != 0:
                    result.append({
                        "symbol": pos["symbol"],
                        "position_amount": position_amt,
                        "entry_price": float(pos["entryPrice"]),
                        "mark_price": float(pos["markPrice"]),
                        "unrealized_pnl": float(pos["unRealizedProfit"]),
                        "liquidation_price": float(pos["liquidationPrice"]),
                        "leverage": int(pos["leverage"]),
                        "margin_type": pos["marginType"],
                        "isolated_margin": float(pos["isolatedMargin"]),
                        "notional": float(pos["notional"]),
                        "side": "LONG" if position_amt > 0 else "SHORT",
                    })

            return result
        except BinanceAPIException as e:
            logger.error("Failed to get positions", error=str(e))
            raise

    def get_position_for_symbol(self, symbol: str) -> Optional[Dict]:
        """Get position for specific symbol."""
        positions = self.get_open_positions(symbol)
        return positions[0] if positions else None

    def _format_quantity(self, symbol: str, quantity: float) -> str:
        """Format quantity according to symbol precision."""
        info = self.get_symbol_info(symbol)
        step_size = info["step_size"]

        # Calculate precision from step size
        precision = 0
        if step_size < 1:
            precision = len(str(step_size).split(".")[-1].rstrip("0"))

        quantity_decimal = Decimal(str(quantity))
        step_decimal = Decimal(str(step_size))

        # Round down to step size
        formatted = quantity_decimal.quantize(step_decimal, rounding=ROUND_DOWN)

        return str(formatted)

    def _format_price(self, symbol: str, price: float) -> str:
        """Format price according to symbol precision."""
        info = self.get_symbol_info(symbol)
        precision = info["price_precision"]

        price_decimal = Decimal(str(price))
        formatted = price_decimal.quantize(
            Decimal("0.1") ** precision,
            rounding=ROUND_DOWN,
        )

        return str(formatted)

    def place_market_order(
        self,
        symbol: str,
        side: str,  # BUY or SELL
        quantity: float,
        reduce_only: bool = False,
    ) -> Dict:
        """Place a market order."""
        try:
            formatted_qty = self._format_quantity(symbol, quantity)

            if self.dry_run:
                logger.info(
                    "DRY RUN: Would place market order",
                    symbol=symbol,
                    side=side,
                    quantity=formatted_qty,
                )
                return {
                    "orderId": f"dry_run_{int(time.time())}",
                    "symbol": symbol,
                    "side": side,
                    "type": "MARKET",
                    "executedQty": formatted_qty,
                }

            order = self.client.futures_create_order(
                symbol=symbol.upper(),
                side=side.upper(),
                type="MARKET",
                quantity=formatted_qty,
                reduceOnly=reduce_only,
            )

            logger.info(
                "Market order placed",
                symbol=symbol,
                side=side,
                order_id=order["orderId"],
                quantity=formatted_qty,
            )
            return order

        except (BinanceAPIException, BinanceOrderException) as e:
            logger.error(
                "Failed to place market order",
                symbol=symbol,
                side=side,
                error=str(e),
            )
            raise

    def place_limit_order(
        self,
        symbol: str,
        side: str,
        quantity: float,
        price: float,
        time_in_force: str = "GTC",
        reduce_only: bool = False,
    ) -> Dict:
        """Place a limit order."""
        try:
            formatted_qty = self._format_quantity(symbol, quantity)
            formatted_price = self._format_price(symbol, price)

            if self.dry_run:
                logger.info(
                    "DRY RUN: Would place limit order",
                    symbol=symbol,
                    side=side,
                    quantity=formatted_qty,
                    price=formatted_price,
                )
                return {
                    "orderId": f"dry_run_{int(time.time())}",
                    "symbol": symbol,
                    "side": side,
                    "type": "LIMIT",
                    "price": formatted_price,
                    "origQty": formatted_qty,
                }

            order = self.client.futures_create_order(
                symbol=symbol.upper(),
                side=side.upper(),
                type="LIMIT",
                timeInForce=time_in_force,
                quantity=formatted_qty,
                price=formatted_price,
                reduceOnly=reduce_only,
            )

            logger.info(
                "Limit order placed",
                symbol=symbol,
                side=side,
                order_id=order["orderId"],
                price=formatted_price,
                quantity=formatted_qty,
            )
            return order

        except (BinanceAPIException, BinanceOrderException) as e:
            logger.error(
                "Failed to place limit order",
                symbol=symbol,
                side=side,
                error=str(e),
            )
            raise

    def place_stop_loss_order(
        self,
        symbol: str,
        side: str,
        quantity: float,
        stop_price: float,
        reduce_only: bool = True,
    ) -> Dict:
        """Place a stop-loss order."""
        try:
            formatted_qty = self._format_quantity(symbol, quantity)
            formatted_stop = self._format_price(symbol, stop_price)

            if self.dry_run:
                logger.info(
                    "DRY RUN: Would place stop loss",
                    symbol=symbol,
                    side=side,
                    stop_price=formatted_stop,
                )
                return {
                    "orderId": f"dry_run_sl_{int(time.time())}",
                    "symbol": symbol,
                    "side": side,
                    "type": "STOP_MARKET",
                    "stopPrice": formatted_stop,
                }

            order = self.client.futures_create_order(
                symbol=symbol.upper(),
                side=side.upper(),
                type="STOP_MARKET",
                stopPrice=formatted_stop,
                quantity=formatted_qty,
                reduceOnly=reduce_only,
            )

            logger.info(
                "Stop loss order placed",
                symbol=symbol,
                side=side,
                order_id=order["orderId"],
                stop_price=formatted_stop,
            )
            return order

        except (BinanceAPIException, BinanceOrderException) as e:
            logger.error(
                "Failed to place stop loss",
                symbol=symbol,
                error=str(e),
            )
            raise

    def place_take_profit_order(
        self,
        symbol: str,
        side: str,
        quantity: float,
        stop_price: float,
        reduce_only: bool = True,
    ) -> Dict:
        """Place a take-profit market order."""
        try:
            formatted_qty = self._format_quantity(symbol, quantity)
            formatted_stop = self._format_price(symbol, stop_price)

            if self.dry_run:
                logger.info(
                    "DRY RUN: Would place take profit",
                    symbol=symbol,
                    side=side,
                    stop_price=formatted_stop,
                )
                return {
                    "orderId": f"dry_run_tp_{int(time.time())}",
                    "symbol": symbol,
                    "side": side,
                    "type": "TAKE_PROFIT_MARKET",
                    "stopPrice": formatted_stop,
                }

            order = self.client.futures_create_order(
                symbol=symbol.upper(),
                side=side.upper(),
                type="TAKE_PROFIT_MARKET",
                stopPrice=formatted_stop,
                quantity=formatted_qty,
                reduceOnly=reduce_only,
            )

            logger.info(
                "Take profit order placed",
                symbol=symbol,
                side=side,
                order_id=order["orderId"],
                stop_price=formatted_stop,
            )
            return order

        except (BinanceAPIException, BinanceOrderException) as e:
            logger.error(
                "Failed to place take profit",
                symbol=symbol,
                error=str(e),
            )
            raise

    def cancel_order(self, symbol: str, order_id: str) -> Dict:
        """Cancel an existing order."""
        try:
            if self.dry_run:
                logger.info("DRY RUN: Would cancel order", symbol=symbol, order_id=order_id)
                return {"symbol": symbol, "orderId": order_id, "status": "CANCELED"}

            result = self.client.futures_cancel_order(
                symbol=symbol.upper(),
                orderId=order_id,
            )
            logger.info("Order cancelled", symbol=symbol, order_id=order_id)
            return result

        except BinanceAPIException as e:
            logger.error("Failed to cancel order", symbol=symbol, order_id=order_id, error=str(e))
            raise

    def get_order_status(self, symbol: str, order_id: str) -> Dict:
        """Get order status."""
        try:
            order = self.client.futures_get_order(
                symbol=symbol.upper(),
                orderId=order_id,
            )
            return {
                "order_id": order["orderId"],
                "symbol": order["symbol"],
                "status": order["status"],
                "side": order["side"],
                "type": order["type"],
                "executed_qty": float(order["executedQty"]),
                "avg_price": float(order.get("avgPrice", 0)),
            }
        except BinanceAPIException as e:
            logger.error("Failed to get order status", symbol=symbol, order_id=order_id, error=str(e))
            raise

    def close_position(self, symbol: str) -> Dict:
        """Close open position for a symbol."""
        position = self.get_position_for_symbol(symbol)
        if not position:
            logger.warning("No open position to close", symbol=symbol)
            return {"status": "no_position"}

        side = "SELL" if position["side"] == "LONG" else "BUY"
        quantity = abs(position["position_amount"])

        return self.place_market_order(
            symbol=symbol,
            side=side,
            quantity=quantity,
            reduce_only=True,
        )