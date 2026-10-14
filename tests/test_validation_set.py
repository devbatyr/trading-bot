"""The labelled news set is well-formed, and scripts/validate_nimble.py runs end-to-end against the fake server."""

import collections
import json
import subprocess
import sys
import threading
from pathlib import Path

import pytest

import fake_nimble

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "tests" / "data" / "news_validation.jsonl"


def rows():
    return [json.loads(line) for line in DATA.read_text().splitlines()]


def test_validation_set_shape():
    from news_filter.schema import EVENT_TYPES

    data = rows()
    assert len(data) == 100 and len({r["id"] for r in data}) == 100
    assert collections.Counter(r["category"] for r in data) == {
        "noise": 20, "hack": 14, "macro": 14, "listing": 12, "delisting": 10, "regulatory": 10, "partnership": 10, "upgrade": 10}
    for r in data:
        e = r["expected"]
        assert e["event_type"] in EVENT_TYPES and e["direction_bias"] in ("bullish", "bearish", "neutral")
        assert e["relevance"] in ("high", "low") and r["direction"] in ("long", "short")
        assert r["headlines"] and all(1 <= h["hours_ago"] <= 23 for h in r["headlines"])
        assert e["adverse_event"] == (e["event_type"] in ("hack", "delisting", "regulatory", "exploit"))


def test_validate_script_against_fake_server():
    server = fake_nimble.serve(port=0)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        out = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "validate_nimble.py"), "--url", f"http://127.0.0.1:{port}", "--bench", "50"],
            capture_output=True, text=True, timeout=120,
        )
    finally:
        server.shutdown()
    assert out.returncode == 0, out.stderr
    assert "examples ok: 100/100" in out.stdout and "adverse_event" in out.stdout
    assert "Latency over 50 requests" in out.stdout
    line = [l for l in out.stdout.splitlines() if l.strip().startswith("adverse_event")][0]
    # keyword heuristic of the fake server: this checks the plumbing (state -> request -> parse -> scoring), not model quality
    assert float(line.split("=")[-1].strip().rstrip("%")) >= 80.0
