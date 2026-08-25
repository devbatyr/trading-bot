#!/usr/bin/env python3
"""Verify Binance Futures API keys with read-only calls.

Usage: venv/bin/python scripts/verify_connection.py
"""
import os
import sys

from dotenv import load_dotenv
from binance.client import Client
from binance.exceptions import BinanceAPIException

load_dotenv()

API_KEY = os.getenv("BINANCE_API_KEY")
API_SECRET = os.getenv("BINANCE_API_SECRET")


def check(mode: str, testnet: bool) -> bool:
    """Check connection in given mode. Returns True on success."""
    print(f"\n=== Проверка в режиме {mode} ===")
    try:
        client = Client(API_KEY, API_SECRET, testnet=testnet)

        # 1. Server time (public, no auth)
        server_time = client.get_server_time()
        print(f"✓ Сервер доступен (server time: {server_time['serverTime']})")

        # 2. Account balance (signed — проверяет сам ключ)
        account = client.futures_account()
        assets = {a["asset"]: a for a in account["assets"]}
        usdt = assets.get("USDT", {})
        print(f"✓ Ключ работает! (futures account OK)")
        print(f"  Margin balance: {float(usdt.get('marginBalance', 0)):.2f} USDT")
        print(f"  Available:      {float(usdt.get('availableBalance', 0)):.2f} USDT")
        print(f"  Unrealized PnL: {float(usdt.get('unrealizedProfit', 0)):.2f} USDT")

        # 3. Position mode / open positions
        positions = client.futures_position_information()
        open_pos = [p for p in positions if float(p["positionAmt"]) != 0]
        print(f"✓ Открытых позиций: {len(open_pos)}")

        # 4. BTC price (market data)
        ticker = client.futures_symbol_ticker(symbol="BTCUSDT")
        print(f"✓ BTC/USDT price: {float(ticker['price']):.2f}")

        # 5. Exchange info — futures trading enabled?
        info = client.futures_exchange_info()
        btc = next(s for s in info["symbols"] if s["symbol"] == "BTCUSDT")
        print(f"✓ Futures market data доступен")
        print(f"  BTCUSDT: minQty={btc['filters'][1]['minQty']}, "
              f"tickSize={btc['filters'][0]['tickSize']}")

        return True

    except BinanceAPIException as e:
        print(f"✗ Ошибка {e.code}: {e.message}")
        if e.code == -2015:
            print("  → Неверный ключ / IP не в whitelist / ключ не для этого окружения")
        elif e.code == -2014:
            print("  → API ключу не включены фьючерсные права (Enable Futures)")
        return False
    except Exception as e:
        print(f"✗ Ошибка подключения: {e}")
        return False


def main():
    if not API_KEY or not API_SECRET:
        print("❌ BINANCE_API_KEY / BINANCE_API_SECRET не найдены в .env")
        sys.exit(1)

    print("Проверяю ключи Binance Futures...")

    prod_ok = check("PROD (боевой)", testnet=False)
    test_ok = check("TESTNET", testnet=True)

    print("\n" + "=" * 50)
    if prod_ok:
        print("✅ КЛЮЧ РАБОТАЕТ НА БОЕВОМ BINANCE")
        print("   В .env должно быть: BINANCE_TESTNET=false")
    elif test_ok:
        print("✅ КЛЮЧ РАБОТАЕТ НА TESTNET")
        print("   В .env должно быть: BINANCE_TESTNET=true")
    else:
        print("❌ Ключ не работает ни в одном окружении")
        print("   Проверь:")
        print("   1. Правильно ли скопированы Key и Secret")
        print("   2. Включены ли права Futures на ключе")
        print("   3. Если включён IP whitelist — добавлен ли туда текущий IP")
    print("=" * 50)


if __name__ == "__main__":
    main()
