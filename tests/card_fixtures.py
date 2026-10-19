"""Fixed card inputs shared by the golden test and the card tests."""

from shared.cards.card_v1 import CardInputs, NewsItemSnapshot, NewsSnapshot, SentimentSnapshot


def golden_inputs() -> CardInputs:
    return CardInputs(
        symbol="SOLUSDT", direction="long", signal_ts="2026-10-16T07:15:00Z", entry=142.30, stop_loss=139.80,
        take_profit=147.30, risk_reward=2.0, tick_size=0.01, session_mode="ACTIVE", timezone="Asia/Almaty",
        ema_alignment="bullish", htf_1h="bullish", htf_4h="neutral", adx=27.2, adx_regime="trending",
        rsi=58.3, rsi_6_ago=44.1, macd_hist=0.31, macd_hist_prev=0.2, stoch_rsi=71.4,
        atr_pct=1.93, atr_percentile=62.0, atr_percentile_days=30, bb_state="normal",
        volume_ratio=1.62, obv_trend="rising", quote_volume_24h=412_300_000,
        structure_tf="15m", structure_state="bullish_bos", bos=True, swing_high=141.90, swing_low=139.95,
        funding_rate=0.00012, oi_change_4h_pct=3.14, liq_total_usd=2_400_000, liq_short_share_pct=78.0,
        btc_trend_15m="bullish", btc_trend_1h="bullish", btc_corr=0.81, btc_corr_label="high", btc_alignment="aligned",
        technical_score=86.2,
        confluences=["ema_alignment", "htf_aligned", "macd_aligned", "volume_expansion", "market_structure", "funding_favorable"],
    )


def golden_news() -> NewsSnapshot:
    return NewsSnapshot([
        NewsItemSnapshot("2026-10-16T05:40:00Z", "Solana Foundation announces Firedancer mainnet rollout schedule.", "cryptopanic", 71),
        NewsItemSnapshot("2026-10-15T22:10:00Z", "Binance adds SOL/USDT to margin cross 10x list.", "binance_announcement"),
    ])


def golden_sentiment() -> SentimentSnapshot:
    return SentimentSnapshot(61, "Greed", 55)
