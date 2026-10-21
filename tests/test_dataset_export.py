"""JSONL export: schema, ordering, labels, no decision leakage; HTTP endpoint == CLI function."""

import json
from datetime import datetime
from pathlib import Path

import jsonschema
import pytest
from fastapi.testclient import TestClient

from card_fixtures import golden_inputs, golden_news
from shared.cards.card_v1 import render_card

SCHEMA = json.loads((Path(__file__).parent / "data" / "dataset_v1.schema.json").read_text())


def seed(db):
    from shared.models import ReplayCandidate, ReplayRun, SignalOutcome, TradeSignal

    card = render_card(golden_inputs(), None, None)
    news_snapshot = {"signal_ts": "2026-10-16T07:15:00Z", "sentiment": None,
                     "items": [{"ts": "2026-10-16T05:40:00Z", "title": "SOL news", "source": "cryptopanic", "scope": "symbol", "votes_pct": None}]}
    with db() as s:
        s.add(ReplayRun(run_id="r1", status="done", date_from=datetime(2026, 1, 1), date_to=datetime(2026, 1, 3)))
        for n, (ts, sym, outcome, r) in enumerate([(datetime(2026, 1, 1, 9), "ETHUSDT", "tp_hit", 1.5), (datetime(2026, 1, 1, 8), "SOLUSDT", "sl_hit", -1.0),
                                                   (datetime(2026, 1, 2, 8), "BTCUSDT", "neutral", 0.2)], start=1):
            s.add(ReplayCandidate(run_id="r1", n=n, symbol=sym, direction="long", signal_ts=ts, entry_price=1.0, stop_loss=0.9, take_profit=1.2,
                                  risk_reward_ratio=2.0, confidence=81.5, technical_score=70.0, card_schema_version="card_v1", card_inputs={},
                                  card_text=card, outcome=outcome, r_multiple=r, mfe_r=1.0, mae_r=-0.5, bars_to_outcome=5, horizon_hours=4,
                                  ambiguous_bar=False, fees_r=0.1, reach_1r={'tp_hit': True, 'sl_hit': False}.get(outcome), taker_fills=3,
                                  maker_fills=0, taker_notional_r=60.0, maker_notional_r=0.0))
        s.add(ReplayCandidate(run_id="r1", n=4, symbol="XRPUSDT", direction="short", signal_ts=datetime(2026, 1, 3, 8), entry_price=1.0, stop_loss=1.1,
                              take_profit=0.8, risk_reward_ratio=2.0, confidence=80.0, technical_score=70.0, card_schema_version="card_v1",
                              card_inputs={}, card_text=card, outcome=None))  # not labelled yet -> not exported
        for sid, (ts, outcome, status) in enumerate([(datetime(2026, 1, 1, 8, 30), "tp_hit", "executed"), (datetime(2026, 1, 3, 9), "sl_hit", "rejected")], start=1):
            sig = TradeSignal(id=sid, symbol="SOLUSDT", direction="long", status=status, entry_price=1.0, stop_loss=0.9, take_profit=1.2, signal_ts=ts,
                              card_text=card, card_schema_version="card_v1", news_snapshot=news_snapshot, confidence_score=83.4,
                              selector_model_version="stub", reject_reason="paused" if status == "rejected" else None, leverage=1, outcome_recorded=True)
            s.add(sig)
            s.flush()
            s.add(SignalOutcome(signal_id=sid, outcome=outcome, r_multiple=1.5 if outcome == "tp_hit" else -1.0, mfe_r=1.2, mae_r=-0.3, bars_to_outcome=4,
                                horizon_hours=4, window_hours=4, ambiguous_bar=False, fees_r=0.1, reach_1r=(outcome == 'tp_hit'),
                                taker_fills=2, maker_fills=0, taker_notional_r=40.0, maker_notional_r=0.0))
        # live signal without a label and one without a card: both excluded
        s.add(TradeSignal(id=3, symbol="X", direction="long", status="pending", signal_ts=datetime(2026, 1, 1), card_text=card, leverage=1, outcome_recorded=False))


def rows(source="all", **kw):
    from api_gateway.dataset_export import iter_export

    return [json.loads(line) for line in iter_export(source, **kw)]


def test_rows_validate_against_contract_schema(db):
    seed(db)
    data = rows()
    assert len(data) == 5
    for row in data:
        jsonschema.validate(row, SCHEMA)


def test_ordered_by_signal_ts_only_labelled_rows(db):
    seed(db)
    data = rows()
    assert [r["signal_ts"] for r in data] == sorted(r["signal_ts"] for r in data)
    assert [r["id"] for r in data] == ["replay:r1:2", "live:1", "replay:r1:1", "replay:r1:3", "live:2"]
    assert not any(r["id"] in ("replay:r1:4", "live:3") for r in data)


def test_neutral_has_null_tp_hit_and_labels_match(db):
    seed(db)
    by_id = {r["id"]: r for r in rows()}
    assert by_id["replay:r1:3"]["labels"]["tp_hit"] is None and by_id["replay:r1:3"]["labels"]["outcome"] == "neutral"
    assert by_id["replay:r1:1"]["labels"]["tp_hit"] is True and by_id["replay:r1:2"]["labels"]["tp_hit"] is False
    assert by_id["replay:r1:1"]["labels"] == {"reach_1r": True, "tp_hit": True, "outcome": "tp_hit", "r_multiple": 1.5, "fees_r": 0.1,
                                              "net_r": 1.4, "mfe_r": 1.0, "mae_r": -0.5, "bars_to_outcome": 5}


def test_decision_never_leaks_into_context(db):
    seed(db)
    for r in rows():
        ctx = r["context"].lower()
        assert not any(w in ctx for w in ("approved", "reason", "no_rule_yet", "paused", "stub", "81.5", "confidence"))
        assert r["decision"]["confidence"] in (81.5, 80.0, 83.4)
    by_id = {r["id"]: r for r in rows()}
    assert by_id["replay:r1:1"]["decision"] == {"source": "none", "confidence": 81.5, "approved": None, "reason": "no_rule_yet"}
    assert by_id["live:2"]["decision"]["reason"] == "paused" and by_id["live:1"]["decision"]["approved"] is True


def test_news_present_and_filters(db):
    seed(db)
    by_id = {r["id"]: r for r in rows()}
    assert by_id["live:1"]["news_present"] is True and by_id["replay:r1:1"]["news_present"] is False
    assert [r["source"] for r in rows("live")] == ["live", "live"]
    from datetime import date
    assert {r["id"] for r in rows(date_from=date(2026, 1, 2), date_to=date(2026, 1, 2))} == {"replay:r1:3"}
    assert rows("replay", run_id="missing") == []


def test_http_endpoint_streams_the_same_lines_as_the_cli_function(db):
    from api_gateway.dataset_export import iter_export
    from api_gateway.main import app

    seed(db)
    resp = TestClient(app).get("/api/v1/dataset/export", params={"source": "all", "from": "2026-01-01", "to": "2026-01-03"})
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("application/x-ndjson")
    from datetime import date
    assert resp.text == "".join(iter_export("all", date(2026, 1, 1), date(2026, 1, 3)))


def test_cli_writes_file(db, tmp_path):
    from api_gateway.dataset_export import main

    seed(db)
    out = tmp_path / "d.jsonl"
    assert main(["--out", str(out), "--source", "replay"]) == 0
    lines = out.read_text().splitlines()
    assert len(lines) == 3 and all(json.loads(l)["source"] == "replay" for l in lines)


def test_cli_manifest(db, tmp_path):
    import hashlib
    from api_gateway.dataset_export import main

    seed(db)
    out = tmp_path / "dataset.jsonl"
    assert main(["--out", str(out), "--manifest"]) == 0
    manifest = json.loads((tmp_path / "dataset.jsonl.manifest.json").read_text())
    assert manifest["rows"] == 5 and manifest["rows_by_source"] == {"replay": 3, "live": 2}
    assert manifest["rows_by_source_outcome"]["replay:neutral"] == 1
    assert manifest["sha256"] == hashlib.sha256(out.read_bytes()).hexdigest()
    assert manifest["dataset_contract"] == "1.2" and manifest["reach_1r"] == {"true": 2, "false": 2, "null": 1} and manifest["replay_run_id"] == "r1" and manifest["schema_version"] == "card_v1" and len(manifest["trading_bot_commit"]) in (7, 40) or manifest["trading_bot_commit"] == "unknown"


def test_contract_1_2_fields(db):
    seed(db)
    by_id = {r["id"]: r for r in rows()}
    row = by_id["replay:r1:2"]
    assert row["group_id"] == "SOLUSDT:2026-01-01" and list(row["questions"]) == ["reach_1r"]
    assert row["labels"]["net_r"] == pytest.approx(row["labels"]["r_multiple"] - row["labels"]["fees_r"])
    assert by_id["replay:r1:3"]["labels"]["reach_1r"] is None   # neutral that never reached +1R
    assert "does the price reach" not in row["context"].lower()


def test_rows_labelled_before_migration_008_are_not_exported(db):
    from shared.models import ReplayCandidate, ReplayRun

    seed(db)
    with db() as s:
        s.add(ReplayRun(run_id="old", status="done", date_from=datetime(2026, 1, 1), date_to=datetime(2026, 1, 3)))
        s.add(ReplayCandidate(run_id="old", n=1, symbol="OLDUSDT", direction="long", signal_ts=datetime(2026, 1, 1, 7), entry_price=1.0,
                              stop_loss=0.9, take_profit=1.2, risk_reward_ratio=2.0, confidence=80.0, technical_score=70.0,
                              card_schema_version="card_v1", card_inputs={}, card_text="x", outcome="sl_hit", r_multiple=-1.0, fees_r=0.1))
    assert rows("replay", run_id="old") == []


def test_control_runs_with_direction_override_are_never_exported(db):
    from shared.models import ReplayCandidate, ReplayRun

    seed(db)
    with db() as s:
        s.add(ReplayRun(run_id="ctl", status="done", date_from=datetime(2026, 1, 1), date_to=datetime(2026, 1, 3),
                        params={"control_run": True, "scanner": {"direction_override": "random"}}))
        s.add(ReplayCandidate(run_id="ctl", n=1, symbol="CTLUSDT", direction="short", signal_ts=datetime(2026, 1, 1, 7), entry_price=1.0,
                              stop_loss=1.1, take_profit=0.8, risk_reward_ratio=2.0, confidence=80.0, technical_score=70.0,
                              card_schema_version="card_v1", card_inputs={}, card_text="x", outcome="sl_hit", r_multiple=-1.0, fees_r=0.1,
                              taker_notional_r=100.0))
    with pytest.raises(ValueError):
        rows("replay", run_id="ctl")
    assert all(r["id"].startswith("replay:r1:") for r in rows("replay"))  # "newest run" skips the control run


def test_rows_with_stop_or_target_equal_to_entry_are_not_exported_and_manifest_counts_them(db, tmp_path):
    from api_gateway.dataset_export import main
    from shared.models import ReplayCandidate, ReplayRun

    seed(db)
    with db() as s:
        s.add(ReplayRun(run_id="cheap", status="done", date_from=datetime(2026, 1, 1), date_to=datetime(2026, 1, 3)))
        base = dict(run_id="cheap", direction="long", signal_ts=datetime(2026, 1, 2, 7), risk_reward_ratio=2.0, confidence=80.0, technical_score=70.0,
                    card_schema_version="card_v1", card_inputs={}, card_text="x", fees_r=0.1, taker_notional_r=50.0, bars_to_outcome=2, horizon_hours=4)
        s.add(ReplayCandidate(n=1, symbol="DOGSUSDT", entry_price=4.5e-5, stop_loss=4.4e-5, take_profit=4.5e-5, outcome="tp_hit", r_multiple=0.0, mfe_r=0.0, mae_r=-0.4, **base))
        s.add(ReplayCandidate(n=2, symbol="DOGSUSDT", entry_price=4.5e-5, stop_loss=4.4e-5, take_profit=4.6e-5, outcome="tp_hit", r_multiple=0.0, mfe_r=0.0, mae_r=-0.4, **base))
        s.add(ReplayCandidate(n=3, symbol="SOLUSDT", entry_price=150.0, stop_loss=147.0, take_profit=156.0, outcome="sl_hit", r_multiple=-1.0, mfe_r=0.2, mae_r=-1.0, **base))
    assert [r["id"] for r in rows("replay", run_id="cheap")] == ["replay:cheap:2", "replay:cheap:3"]
    out = tmp_path / "d.jsonl"
    assert main(["--out", str(out), "--source", "replay", "--run-id", "cheap", "--manifest"]) == 0
    manifest = json.loads((tmp_path / "d.jsonl.manifest.json").read_text())
    assert manifest["rows"] == 2 and manifest["price_sanity"] == {"excluded_level_equals_entry": 1, "tp_hit_zero_mfe": 1, "short_distance": 1}
