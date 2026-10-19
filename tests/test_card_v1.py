"""card_v1: golden text, structure without news, no decision/label leakage, rounding, trimming."""

import json
import re
from pathlib import Path

import pytest

from card_fixtures import golden_inputs, golden_news, golden_sentiment
from shared.cards.card_v1 import (
    MAX_CARD_TOKENS, NO_NEWS, CardInputs, NewsItemSnapshot, NewsSnapshot, SentimentSnapshot, approx_tokens, fmt_price,
    render_card,
)

GOLDEN = Path(__file__).parent / "data" / "card_v1_golden.txt"
TITLES = ["SETUP", "TREND", "MOMENTUM", "VOLATILITY", "VOLUME", "MARKET STRUCTURE", "DERIVATIVES", "BTC CONTEXT", "SCORE",
          "NEWS (last 24h)", "MARKET SENTIMENT"]


def headings(text):
    return [b.split("\n", 1)[0] for b in text.split("\n\n")]


def test_golden_card_is_byte_identical():
    assert render_card(golden_inputs(), golden_news(), golden_sentiment()).encode() == GOLDEN.read_bytes()


def test_golden_matches_contract_templates():
    text = GOLDEN.read_text()
    assert "Symbol: SOLUSDT (USDT-M perpetual). Direction: LONG. Timeframe: 15m." in text
    assert "Entry 142.30, stop-loss 139.80 (-1.76%), take-profit 147.30 (+3.51%), risk/reward 2.0." in text
    assert "Session: ACTIVE, 2026-10-16 12:15 Asia/Almaty (Friday)." in text  # the contract example says Thursday; 16 Oct 2026 is a Friday
    assert "EMA 20/50/200 aligned bullish on 15m. 1h trend: bullish. 4h trend: neutral. ADX 27 (trending)." in text
    assert "RSI(14) 58, rising from 44 over last 6 bars. MACD histogram positive and expanding. Stochastic RSI 71." in text
    assert "ATR(14) 1.9% of price, 62nd percentile over 30 days. Bollinger width normal, no squeeze." in text
    assert "Volume 1.6x SMA(20). OBV rising. 24h quote volume 412M USDT." in text
    assert "Funding rate +0.012% (neutral). Open interest +3.1% over 4h. Liquidations last 1h: 2.4M USDT, 78% shorts." in text
    assert "Fear & Greed index 61 (Greed), yesterday 55." in text


def test_without_news_all_eleven_headings_in_order():
    for news, regime in ((None, None), (NewsSnapshot([]), None)):
        text = render_card(golden_inputs(), news, regime)
        assert headings(text) == TITLES
        assert text.count(NO_NEWS) == 2  # NEWS and MARKET SENTIMENT say so explicitly
    with_news = render_card(golden_inputs(), golden_news(), golden_sentiment())
    assert headings(with_news) == TITLES


def test_missing_values_stay_on_their_line_as_not_available():
    c = CardInputs(symbol="ETHUSDT", direction="short", signal_ts="2026-01-05T08:00:00Z", entry=3000.0, stop_loss=3030.0,
                   take_profit=2940.0, risk_reward=2.0)  # everything optional left empty (like a bare replay row)
    text = render_card(c)
    assert headings(text) == TITLES
    for phrase in ("ADX not available", "Liquidations last 1h: not available", "Open interest change over 4h not available",
                   "Funding rate not available", "BTC context not available", "ATR(14) not available"):
        assert phrase in text
    assert "Confluence 0 of 7: none." in text


def test_card_roundtrips_through_json():
    c = golden_inputs()
    again = CardInputs.from_dict(json.loads(json.dumps(c.to_dict())))
    assert again == c
    news = NewsSnapshot.from_dict(json.loads(json.dumps(golden_news().to_dict())))
    reg = SentimentSnapshot.from_dict(json.loads(json.dumps(golden_sentiment().to_dict())))
    assert render_card(again, news, reg) == render_card(c, golden_news(), golden_sentiment())


FORBIDDEN = re.compile(r"approv|reject|selector|probabilit|decision|confidence|outcome|tp_hit|sl_hit|r_multiple|nimble", re.I)


def test_no_decision_or_label_words_in_card():
    for news in (None, golden_news()):
        assert not FORBIDDEN.search(render_card(golden_inputs(), news, golden_sentiment()))
    # and the inputs carry no such fields at all
    assert not [f for f in golden_inputs().to_dict() if FORBIDDEN.search(f)]


def test_price_precision_follows_tick_size():
    assert fmt_price(142.3049, 0.01) == "142.30"
    assert fmt_price(0.0123456, 0.0001) == "0.0123"
    assert fmt_price(64123.456, 0.1) == "64123.5"
    assert "." not in fmt_price(2.5, 1.0)  # integer tick -> no decimals
    assert fmt_price(0.00004567, 0.00000001) == "0.00004567"
    assert fmt_price(142.30, None) == "142.3"


def test_trimming_drops_oldest_news_lines_whole():
    items = [NewsItemSnapshot(f"2026-10-16T{h:02d}:{m:02d}:00Z", f"Headline number {h}-{m} " + "x" * 300, "cryptopanic")
             for h in range(0, 7) for m in range(0, 60, 2)]  # ~210 long items
    text = render_card(golden_inputs(), NewsSnapshot(items), golden_sentiment())
    assert approx_tokens(text) <= MAX_CARD_TOKENS
    news_block = text.split("NEWS (last 24h)\n", 1)[1].split("\n\nMARKET SENTIMENT")[0].split("\n")
    kept = [l for l in news_block if l.startswith("[")]
    assert 0 < len(kept) < len(items)
    assert all(l.endswith(")") for l in kept)  # no line cut in the middle
    assert kept[0].startswith("[2026-10-16 06:58 UTC]")  # newest survives
    assert news_block[-1] == "No negative events found."


def test_negative_keywords_change_the_summary_line_only():
    news = NewsSnapshot([NewsItemSnapshot("2026-10-16T05:40:00Z", "Bridge exploited, funds drained", "cryptopanic")])
    text = render_card(golden_inputs(), news, None)
    assert "Possible negative events in headlines: drain, exploit." in text
