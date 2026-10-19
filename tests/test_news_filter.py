"""News-filter (Nimble) plumbing against a fake server: schema, client, state, regime, service, consumer."""

import asyncio
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from fake_nimble import answer
from test_pipeline_phase0 import FakeMQ, _add_signal

NOW = datetime.now(timezone.utc)


class FakeRedis:
    def __init__(self):
        self.data = {}

    async def get(self, key):
        return self.data.get(key)

    async def setex(self, key, ttl, value):
        self.data[key] = value


def mock_client(handler_calls: list, status=200, exc=None, body_fn=None):
    """httpx client whose transport records calls and answers like the fake Nimble."""

    def handler(request: httpx.Request) -> httpx.Response:
        handler_calls.append(json.loads(request.content))
        if exc is not None:
            raise exc
        if status != 200:
            return httpx.Response(status, text="boom")
        payload = body_fn(handler_calls[-1]) if body_fn else answer(handler_calls[-1])
        return httpx.Response(200, json=payload)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def make_nimble(calls, **kw):
    from news_filter.nimble_client import NimbleClient

    http = kw.pop("http", None) or mock_client(calls)
    return NimbleClient("http://nimble", "test-model", timeout_seconds=3, http_client=http, cooldown_seconds=30, **kw)


def run(coro):
    return asyncio.run(coro)


# ---- schema ---------------------------------------------------------------------------------------------

def test_schema_has_the_six_roadmap_questions():
    from news_filter.schema import QUESTIONS, SCHEMA_VERSION

    assert set(QUESTIONS) == {"adverse_event", "event_type", "direction_bias", "direction_conflict", "market_regime", "news_relevance"}
    assert {q.type for q in QUESTIONS.values()} == {"noul", "choice", "score"}
    assert all(q.fallback in q.options for q in QUESTIONS.values())
    assert isinstance(SCHEMA_VERSION, int)


def test_normalize_is_closed_set_and_sums_to_one():
    from news_filter.schema import EVENT_TYPE, normalize

    probs = normalize(EVENT_TYPE, {"hack": 3, "none": 1, "martian_event": 100, "noise": -5, "bad": "x"})
    assert set(probs) == set(EVENT_TYPE.options)
    assert probs["hack"] == pytest.approx(0.75) and probs["none"] == pytest.approx(0.25)
    assert sum(probs.values()) == pytest.approx(1.0)
    assert normalize(EVENT_TYPE, {"martian_event": 1}) is None
    assert normalize(EVENT_TYPE, "not a dict") is None


def test_derive_requires_adverse_event_and_falls_back_elsewhere():
    from news_filter.schema import SchemaError, derive_symbol_features

    with pytest.raises(SchemaError):
        derive_symbol_features({"event_type": {"none": 1}}, "long")
    f = derive_symbol_features({"adverse_event": {"yes": 0.2, "no": 0.8}}, "long")
    assert f["adverse_event_p"] == pytest.approx(0.2)
    assert set(f["fallbacks_used"]) == {"event_type", "direction_bias", "direction_conflict", "news_relevance"}
    assert f["event_type"]["top"] == "none" and f["news_relevance"]["expected"] == 1.0


def test_consistency_warnings_annotate_only():
    from news_filter.schema import derive_symbol_features

    f = derive_symbol_features(
        {"adverse_event": {"yes": 0.9, "no": 0.1}, "event_type": {"none": 1.0}, "direction_bias": {"bullish": 1.0},
         "direction_conflict": {"yes": 0.05, "no": 0.95}, "news_relevance": {"1": 1.0}}, "short")
    assert "adverse_event_without_event_type" in f["warnings"]
    assert "bias_conflicts_with_trade_but_conflict_low" in f["warnings"]
    assert "adverse_event_on_irrelevant_news" in f["warnings"]
    assert f["adverse_event_p"] == pytest.approx(0.9)  # numbers untouched


# ---- client ---------------------------------------------------------------------------------------------

def test_client_success_and_request_shape():
    from news_filter.schema import SYMBOL_QUESTIONS

    async def go():
        calls = []
        client = make_nimble(calls)
        answers, cached = await client.ask("Asset: X\nNews window: 24h\nNews about X:\n- hack", SYMBOL_QUESTIONS, "sym:X")
        await client.close()
        return calls, answers, cached

    calls, answers, cached = run(go())
    assert not cached and answers["adverse_event"]["yes"] > 0.9
    body = calls[0]
    assert body["model"] == "test-model" and "state" in body
    assert [q["id"] for q in body["questions"]] == ["adverse_event", "event_type", "direction_bias", "direction_conflict", "news_relevance"]


def test_client_cache_by_symbol_state_and_schema_version():
    from news_filter import nimble_client
    from news_filter.schema import SYMBOL_QUESTIONS

    async def go():
        calls = []
        redis = FakeRedis()
        client = make_nimble(calls, redis_client=redis)
        _, c1 = await client.ask("state A", SYMBOL_QUESTIONS, "sym:X")
        _, c2 = await client.ask("state A", SYMBOL_QUESTIONS, "sym:X")
        _, c3 = await client.ask("state B", SYMBOL_QUESTIONS, "sym:X")
        _, c4 = await client.ask("state A", SYMBOL_QUESTIONS, "sym:Y")
        await client.close()
        return calls, (c1, c2, c3, c4), redis

    calls, flags, redis = run(go())
    assert flags == (False, True, False, False) and len(calls) == 3
    assert all(":v1:" in k for k in redis.data)
    assert nimble_client.cache_key("sym:X", "m", "s") != nimble_client.cache_key("sym:X", "m", "s2")


def test_client_retries_once_on_5xx_then_unavailable_then_circuit_opens():
    from news_filter.nimble_client import NimbleUnavailable
    from news_filter.schema import SYMBOL_QUESTIONS

    async def go():
        calls = []
        client = make_nimble(calls, http=mock_client(calls, status=503))
        with pytest.raises(NimbleUnavailable) as first:
            await client.ask("s", SYMBOL_QUESTIONS, "sym:X")
        n_after_first = len(calls)
        with pytest.raises(NimbleUnavailable) as second:
            await client.ask("s2", SYMBOL_QUESTIONS, "sym:X")
        await client.close()
        return first.value.reason, n_after_first, second.value.reason, len(calls)

    reason1, n1, reason2, n2 = run(go())
    assert (reason1, n1) == ("http_5xx", 2)       # original + exactly one retry
    assert (reason2, n2) == ("circuit_open", 2)   # breaker: no further request while Nimble is down


def test_client_timeout_and_no_retry_on_4xx_and_malformed():
    from news_filter.nimble_client import NimbleUnavailable
    from news_filter.schema import SYMBOL_QUESTIONS

    async def case(**kw):
        calls = []
        client = make_nimble(calls, http=mock_client(calls, **kw))
        with pytest.raises(NimbleUnavailable) as e:
            await client.ask("s", SYMBOL_QUESTIONS, "sym:X")
        await client.close()
        return e.value.reason, len(calls)

    assert run(case(exc=httpx.ReadTimeout("slow"))) == ("timeout", 2)
    assert run(case(status=400)) == ("http_4xx", 1)
    assert run(case(body_fn=lambda req: {"unexpected": 1})) == ("malformed_response", 1)


# ---- state ----------------------------------------------------------------------------------------------

def _ctx(items=(), general=(), ann=(), fng=None):
    from news_filter.enrichment import NewsContext

    return NewsContext(fear_and_greed=fng, symbol_news=list(items), general_news=list(general), announcements=list(ann))


def _item(title, hours_ago, source="cryptopanic"):
    from news_filter.enrichment import NewsItem

    return NewsItem(title=title, source=source, published_at=NOW - timedelta(hours=hours_ago))


def build(ctx, body=None, direction="short"):
    from news_filter.state import build_symbol_state

    return build_symbol_state("ETHUSDT", direction, ctx, body or {}, 0.0001, 0.0005, now=NOW)


def test_state_has_direction_only_last_24h_and_funding_line():
    ctx = _ctx(items=[_item("fresh ETH news", 2), _item("stale ETH news", 30)], fng={"value": 20, "classification": "Extreme Fear"})
    text, sources = build(ctx, {"funding_rate": 0.0007, "open_interest": 123456.0})
    assert "Planned trade: SHORT." in text
    assert "fresh ETH news" in text and "stale ETH news" not in text
    assert "Fear & Greed index: 20/100 (Extreme Fear)" in text
    assert "Funding rate: +0.0700% per 8h (EXTREME positive" in text and "Open interest: 123,456" in text
    assert sources["cryptopanic_symbol"] == 1 and sources["window_hours"] == 24


def test_state_is_trimmed_to_budget_keeping_header_and_market_lines():
    from news_filter.state import MAX_STATE_CHARS

    many = [_item("x" * 400 + str(i), 1) for i in range(500)]
    text, sources = build(_ctx(items=many, general=many, ann=[_item("y" * 400, 1, "binance_announcement")] * 50), {"funding_rate": 0.0})
    assert len(text) <= MAX_STATE_CHARS and sources["state_chars"] == len(text)
    assert text.startswith("Asset: ETH") and "Funding rate" in text


# ---- regime: one request per scan -----------------------------------------------------------------------

def test_market_regime_is_requested_once_per_scan_id():
    from news_filter.regime import RegimeProvider

    async def go():
        calls = []
        provider = RegimeProvider(make_nimble(calls))
        ctx = _ctx(fng={"value": 15, "classification": "Extreme Fear"})
        results = await asyncio.gather(*[provider.get("scan-1", ctx) for _ in range(12)])
        await provider.get("scan-1", ctx)
        await provider.get("scan-2", ctx)
        return calls, results

    calls, results = run(go())
    assert len(calls) == 2  # scan-1 once (12 concurrent + 1 later callers), scan-2 once
    assert all(r["top"] == "risk_off" for r in results)
    assert [q["id"] for q in calls[0]["questions"]] == ["market_regime"]


def test_market_regime_failure_is_cached_per_scan():
    from news_filter.regime import RegimeProvider

    async def go():
        calls = []
        provider = RegimeProvider(make_nimble(calls, http=mock_client(calls, status=503)))
        r = [await provider.get("scan-1", _ctx()) for _ in range(5)]
        return calls, r

    calls, r = run(go())
    assert r == [None] * 5 and len(calls) == 2  # one request (+1 retry), not one per symbol


# ---- service + consumer ---------------------------------------------------------------------------------

class FakeSources:
    def __init__(self, ctx):
        self.ctx = ctx

    async def gather(self, symbol):
        return self.ctx


def make_service(ctx, calls, http=None, threshold=0.70):
    from news_filter.regime import RegimeProvider
    from news_filter.service import NewsFilterService
    from shared.config import get_config

    config = get_config().model_copy(update={
        "news_adverse_block_threshold": threshold, "nimble_model": "test-model", "news_filter_mode": "decide", "nimble_enabled": True})
    nimble = make_nimble(calls, http=http)
    return NewsFilterService(config, nimble, FakeSources(ctx), RegimeProvider(nimble))


RAW = {
    "symbol": "ETHUSDT", "direction": "long", "confidence": 80.0, "entry_price": 100.0, "stop_loss": 98.0,
    "take_profit": 104.0, "risk_reward_ratio": 2.0, "scan_id": "scan-1", "funding_rate": 0.0001,
}


def test_hack_news_sets_news_block_and_records_features(db):
    from news_filter.consumer import handle_raw_signal
    from shared.models import TradeSignal

    sid = _add_signal(db)
    mq = FakeMQ()
    calls = []

    async def go():
        service = make_service(_ctx(items=[_item("ETH bridge hacked, $90M drained by attacker", 1)]), calls)
        await handle_raw_signal({**RAW, "signal_id": sid}, mq, service)

    run(go())
    key, event = mq.published[0]
    assert key == "signal.scored" and event.news_block is True and event.news_bypassed is False
    f = event.news_features
    assert f["status"] == "ok" and f["schema_version"] == 1 and f["adverse_event_p"] >= 0.9
    assert f["event_type"]["top"] == "hack" and f["market_regime"] is not None and f["sources"]["window_hours"] == 24
    assert f["news_block"] is True and f["block_threshold"] == 0.70
    with db() as s:
        assert s.get(TradeSignal, sid).news_features["adverse_event_p"] == f["adverse_event_p"]
    assert len(calls) == 2  # one per-symbol request + one market_regime request


def test_benign_news_is_not_blocked_and_threshold_is_configurable(db):
    from news_filter.consumer import handle_raw_signal

    ctx = _ctx(items=[_item("ETH lawsuit filed against foundation", 1)])  # fake gives p=0.80
    sid = _add_signal(db)
    for threshold, expected in ((0.70, True), (0.85, False)):
        mq = FakeMQ()
        run(handle_raw_signal({**RAW, "signal_id": sid}, mq, make_service(ctx, [], threshold=threshold)))
        assert mq.published[0][1].news_block is expected

    mq = FakeMQ()
    run(handle_raw_signal({**RAW, "signal_id": sid}, mq, make_service(_ctx(items=[_item("ETH listing announced on a major exchange", 1)]), [])))
    assert mq.published[0][1].news_block is False and mq.published[0][1].news_features["direction_bias"]["top"] == "bullish"


def test_nimble_down_falls_back_to_unavailable_and_bypass(db):
    from news_filter.consumer import handle_raw_signal
    from shared.models import TradeSignal

    sid = _add_signal(db)
    mq = FakeMQ()
    calls = []
    service = make_service(_ctx(), calls, http=mock_client(calls, exc=httpx.ConnectError("down")))
    run(handle_raw_signal({**RAW, "signal_id": sid}, mq, service))

    event = mq.published[0][1]
    assert event.news_features == {"status": "unavailable"}
    assert event.news_bypassed is True and event.news_block is False
    with db() as s:
        assert s.get(TradeSignal, sid).news_features == {"status": "unavailable"}


def test_unusable_answer_without_adverse_event_is_bypassed(db):
    from news_filter.consumer import handle_raw_signal

    sid = _add_signal(db)
    mq = FakeMQ()
    calls = []
    http = mock_client(calls, body_fn=lambda req: {"answers": {"event_type": {"hack": 1.0}}})
    run(handle_raw_signal({**RAW, "signal_id": sid}, mq, make_service(_ctx(), calls, http=http)))
    assert mq.published[0][1].news_bypassed is True


# ---- selector + executor --------------------------------------------------------------------------------

def _scored(sid, **kw):
    return {**RAW, "signal_id": sid, "news_features": {"status": "ok", "adverse_event_p": 0.5}, "news_bypassed": False,
            "news_block": False, **kw}


def _decide_config():
    from shared.config import get_config

    return get_config().model_copy(update={"news_filter_mode": "decide"})


def test_selector_rejects_news_block_without_selecting(db):
    from selector.consumer import handle_scored_signal
    from shared.models import TradeSignal

    sid = _add_signal(db)
    mq = FakeMQ()
    run(handle_scored_signal(_scored(sid, news_block=True, news_features={"status": "ok", "adverse_event_p": 0.93}), mq,
                             _decide_config()))

    assert [k for k, _ in mq.published] == ["signal.rejected"]
    event = mq.published[0][1]
    assert event.rejected_by == "news_block" and "0.93" in event.reject_reason
    with db() as s:
        sig = s.get(TradeSignal, sid)
        assert sig.status == "rejected" and sig.reject_reason.startswith("news_block") and sig.rejected_at is not None


def test_selector_size_factor_for_bypass_and_normal(db):
    from selector.consumer import handle_scored_signal
    from shared.config import get_config

    sid = _add_signal(db)
    config = get_config().model_copy(update={"news_bypass_size_factor": 0.5, "news_filter_mode": "decide"})
    for kwargs, expected in (({"news_bypassed": True, "news_features": {"status": "unavailable"}}, 0.5), ({}, 1.0)):
        mq = FakeMQ()
        run(handle_scored_signal(_scored(sid, **kwargs), mq, config))
        key, event = mq.published[0]
        assert key == "signal.selected" and event.size_factor == expected


def db_reset(db):
    from shared.models import ExecutedTrade

    with db() as s:
        s.query(ExecutedTrade).delete()


def _execute(db, size_factor):
    """Real OrderExecutor + real PortfolioRiskManager on SQLite, exchange mocked (DRY_RUN)."""
    from unittest.mock import MagicMock
    from order_executor.executor import OrderExecutor

    from shared.models import TradeSignal

    with db() as s:  # wide stop: small notional, so the real risk manager accepts it
        sig = TradeSignal(symbol="ETHUSDT", direction="long", status="approved", entry_price=100.0, stop_loss=50.0,
                          take_profit=200.0, leverage=3)
        s.add(sig)
        s.flush()
        sid = sig.id
    exchange = MagicMock()
    exchange.get_account_balance.return_value = {"available_balance": 10_000.0, "wallet_balance": 10_000.0}
    exchange.place_market_order.side_effect = lambda **kw: {"orderId": "x", "avgPrice": 100.0, "executedQty": kw["quantity"]}
    exchange.place_stop_loss_order.return_value = {"orderId": "sl"}
    exchange.place_take_profit_order.return_value = {"orderId": "tp"}
    executor = OrderExecutor(exchange=exchange)
    trade = executor.execute_signal(sid, size_factor)
    return trade, executor, exchange


def test_executor_scales_position_by_size_factor_and_never_above_one(db):
    full, executor, _ = _execute(db, 1.0)
    assert full is not None, executor.last_failure
    db_reset(db)
    half, _, _ = _execute(db, 0.5)
    db_reset(db)
    boosted, _, _ = _execute(db, 3.0)
    assert half.entry_quantity == pytest.approx(full.entry_quantity * 0.5, rel=1e-3)
    assert boosted.entry_quantity == pytest.approx(full.entry_quantity, rel=1e-3)  # > 1 clamped to 1


def test_executor_rejects_non_positive_size_factor(db):
    trade, executor, exchange = _execute(db, 0)
    assert trade is None and executor.last_failure[0] == "selector"
    exchange.place_market_order.assert_not_called()


# ---- collect mode (default): cards are built, Nimble is not called ---------------------------------------

def _card_inputs():
    from card_fixtures import golden_inputs

    return golden_inputs().to_dict()


def test_collect_mode_builds_card_from_news_and_never_calls_nimble(db):
    from news_filter.consumer import handle_raw_signal
    from news_filter.enrichment import NewsItem
    from news_filter.service import NewsFilterService
    from shared.cards.card_v1 import CardInputs, news_for_card, render_card
    from shared.config import get_config
    from shared.models import TradeSignal

    sid = _add_signal(db)
    mq = FakeMQ()
    sig_ts = "2026-10-16T07:15:00Z"
    now = datetime(2026, 10, 16, 7, 15, tzinfo=timezone.utc)
    ctx = _ctx(
        items=[
            NewsItem("Fresh news", "cryptopanic", now - timedelta(hours=2), 71.0),
            NewsItem("Too old news", "cryptopanic", now - timedelta(hours=30)),
            NewsItem("From the future", "cryptopanic", now + timedelta(minutes=20)),
        ],
        fng={"value": 61, "classification": "Greed", "yesterday": 55},
    )
    config = get_config().model_copy(update={"news_filter_mode": "collect", "nimble_enabled": False})
    service = NewsFilterService(config, None, FakeSources(ctx), None)
    body = {**RAW, "signal_id": sid, "signal_ts": sig_ts, "card_inputs": _card_inputs()}
    run(handle_raw_signal(body, mq, service))

    event = mq.published[0][1]
    assert event.news_block is False and event.news_features["status"] == "collect" and event.card_schema_version == "card_v1"
    with db() as s:
        row = s.get(TradeSignal, sid)
        titles = [i["title"] for i in row.news_snapshot["items"]]
        assert titles == ["Fresh news"] and row.news_snapshot["sentiment"]["yesterday"] == 55  # nothing older/newer than the window
        news, sentiment = news_for_card(row.news_snapshot)
        assert row.card_text == render_card(CardInputs.from_dict(row.card_inputs or body["card_inputs"]), news, sentiment)
        assert "Fresh news (CryptoPanic, bullish votes 71%)" in row.card_text and "Too old" not in row.card_text
        assert row.card_schema_version == "card_v1" and "Fear & Greed index 61 (Greed), yesterday 55." in row.card_text


def test_collect_mode_without_news_sources_still_renders_the_card(db):
    from news_filter.consumer import handle_raw_signal
    from news_filter.service import NewsFilterService
    from shared.cards.card_v1 import NO_NEWS
    from shared.config import get_config
    from shared.models import TradeSignal

    class BrokenSources:
        async def gather(self, symbol):
            raise RuntimeError("all sources down")

    sid = _add_signal(db)
    mq = FakeMQ()
    service = NewsFilterService(get_config().model_copy(update={"news_filter_mode": "collect"}), None, BrokenSources(), None)
    run(handle_raw_signal({**RAW, "signal_id": sid, "signal_ts": "2026-10-16T07:15:00Z", "card_inputs": _card_inputs()}, mq, service))

    assert len(mq.published) == 1  # the signal goes on
    with db() as s:
        text = s.get(TradeSignal, sid).card_text
    assert text.count(NO_NEWS) == 2


def test_selector_in_collect_mode_ignores_news_flags(db):
    from selector.consumer import handle_scored_signal
    from shared.config import get_config

    sid = _add_signal(db)
    mq = FakeMQ()
    config = get_config().model_copy(update={"news_filter_mode": "collect", "news_bypass_size_factor": 0.5})
    run(handle_scored_signal(_scored(sid, news_block=True, news_bypassed=True), mq, config))
    key, event = mq.published[0]
    assert key == "signal.selected" and event.size_factor == 1.0
