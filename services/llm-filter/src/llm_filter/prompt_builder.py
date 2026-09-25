"""Prompt builder for LLM trade signal analysis."""

from typing import Any, Optional


SYSTEM_PROMPT = """Ты — ведущий количественный трейдер и риск-менеджер криптовалютных деривативов на Binance Futures.
Твоя цель — критически оценить качество торгового сигнала, проверить соотношение риск/прибыль (R:R), согласованность индикаторов, тренда старшего таймфрейма и структуры рынка.

Правила оценки:
1. Рекомендация "APPROVE": качество >= 7, R:R >= 2.0, тренд согласован, нет экстремального неблагоприятного фандинга.
2. Рекомендация "ADJUST": сетап хороший, но стоп-лосс слишком узкий/широкий или тейк-профит стоит скорректировать.
3. Рекомендация "REJECT": противоречивые индикаторы, контртренд без разворотной структуры, плохой R:R (< 1.5), высокий риск ликвидаций.

Ты ДОЛЖЕН вернуть СТРОГО один валидный JSON-объект без форматирования markdown и без лишнего текста:
{
  "quality_score": <целое число от 1 до 10>,
  "recommendation": <"APPROVE" | "REJECT" | "ADJUST">,
  "confidence_adjustment": <целое число от -20 до 20>,
  "adjusted_sl": <число или null>,
  "adjusted_tp": <число или null>,
  "reasoning": <емкое профессиональное обоснование на русском языке, 2-3 предложения>,
  "risks": [<ключевой риск 1 на русском>, <ключевой риск 2 на русском>],
  "tags": [<тег 1>, <тег 2>]
}
"""


def build_analysis_prompt(signal_data: dict[str, Any]) -> str:
    """Build user prompt describing the trade setup for Ollama."""
    symbol = signal_data.get("symbol", "UNKNOWN")
    direction = str(signal_data.get("direction", "long")).upper()
    entry = signal_data.get("entry_price", 0.0)
    sl = signal_data.get("stop_loss", 0.0)
    tp = signal_data.get("take_profit", 0.0)
    rr = signal_data.get("risk_reward_ratio", 0.0)
    confidence = signal_data.get("confidence", 0.0)
    tech_score = signal_data.get("technical_score", 0.0)
    htf_trend = signal_data.get("higher_tf_trend", "neutral")
    funding = signal_data.get("funding_rate")
    confluences = signal_data.get("confluences", [])
    structure = signal_data.get("market_structure", {})
    indicators = signal_data.get("indicators", {})
    news_sentiment = signal_data.get("news_sentiment")
    news_titles = signal_data.get("news_titles", [])

    lines = [
        f"Оцени торговый сетап по инструменту {symbol}:",
        f"- Направление: {direction}",
        f"- Цена входа: {entry:,.4f}",
        f"- Stop Loss: {sl:,.4f}",
        f"- Take Profit: {tp:,.4f}",
        f"- Соотношение Risk/Reward: 1:{rr:.2f}",
        f"- Базовый скор: {tech_score:.1f}/100, Уверенность алгоритма: {confidence * 100:.1f}%",
        f"- Тренд старшего таймфрейма (4h/1h): {htf_trend}",
    ]

    if funding is not None:
        lines.append(f"- Текущий Funding Rate: {funding:.5f}")

    if indicators:
        rsi = indicators.get("rsi")
        macd = indicators.get("macd")
        ema_trend = indicators.get("trend")
        ind_str = []
        if rsi is not None:
            ind_str.append(f"RSI={rsi:.1f}")
        if macd is not None:
            ind_str.append(f"MACD={macd}")
        if ema_trend:
            ind_str.append(f"EMA_trend={ema_trend}")
        if ind_str:
            lines.append(f"- Индикаторы: {', '.join(ind_str)}")

    if structure:
        regime = structure.get("regime")
        bos = structure.get("bos")
        choch = structure.get("choch")
        ob = structure.get("order_block")
        patterns = structure.get("patterns", [])
        struct_details = []
        if regime:
            struct_details.append(f"Режим={regime}")
        if bos:
            struct_details.append("BOS подтвержден")
        if choch:
            struct_details.append("CHOCH подтвержден")
        if ob:
            struct_details.append(f"OrderBlock={ob.get('type', 'OB')}")
        if patterns:
            struct_details.append(f"Свечные паттерны: {', '.join(patterns)}")
        if struct_details:
            lines.append(f"- Рыночная структура: {', '.join(struct_details)}")

    if confluences:
        lines.append(f"- Подтверждения (Confluences): {', '.join(confluences)}")

    if news_sentiment:
        lines.append(f"- Сентимент новостей: {news_sentiment}")
        if news_titles:
            lines.append(f"  Заголовки: {'; '.join(news_titles[:2])}")

    return "\n".join(lines)
