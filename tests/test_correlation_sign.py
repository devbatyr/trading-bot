"""BTC correlation filter respects the sign of the correlation."""

from signal_generator.filters.correlation import DirectionalBTCCorrelation as C


def adj(direction, corr, trend):
    return C.evaluate_adjustment("ETHUSDT", direction, corr, trend)[0]


def test_positive_correlation_follows_btc():
    assert adj("long", 0.8, "bullish") == 8.0
    assert adj("short", 0.8, "bullish") == -20.0
    assert adj("short", 0.8, "bearish") == 8.0
    assert adj("long", 0.5, "bullish") == 4.0
    assert adj("long", 0.5, "bearish") == -10.0


def test_negative_correlation_inverts_expected_direction():
    # asset moves opposite to BTC: BTC bullish favours shorts
    assert adj("short", -0.8, "bullish") == 8.0
    assert adj("long", -0.8, "bullish") == -20.0
    assert adj("long", -0.8, "bearish") == 8.0
    assert adj("short", -0.5, "bearish") == -10.0
    assert adj("short", -0.5, "bullish") == 4.0


def test_weak_correlation_is_neutral_both_signs():
    for c in (0.1, -0.1, 0.29, -0.29):
        for d in ("long", "short"):
            for t in ("bullish", "bearish", "neutral"):
                assert adj(d, c, t) == 0.0


def test_neutral_btc_and_btc_itself():
    assert adj("long", -0.9, "neutral") == 0.0
    assert C.evaluate_adjustment("BTCUSDT", "long", 1.0, "bearish")[0] == 0.0
