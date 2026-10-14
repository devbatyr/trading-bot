#!/usr/bin/env python3
"""Runs the labelled news set (tests/data/news_validation.jsonl) through a live Nimble server.

  python scripts/validate_nimble.py --url http://llm-server:11434 --model nimble-v3:9b-q4_K_M
  python scripts/validate_nimble.py --url ... --bench 60          # + latency over >= 50 requests
  python scripts/validate_nimble.py --url http://127.0.0.1:11434 --limit 20   # against tests/fake_nimble.py (plumbing only)

It uses exactly the production code path (state builder, closed-set schema, NimbleClient), prints accuracy per
field and the distribution of p(adverse_event). Thresholds are NOT tuned here: re-run after every change of model
or quantisation, then decide (ROADMAP: calibration happens in phase 2/6).
"""

import argparse
import asyncio
import json
import statistics
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for src in (ROOT / "shared" / "src", ROOT / "services" / "news-filter" / "src"):
    sys.path.insert(0, str(src))

from news_filter.enrichment import NewsContext, NewsItem  # noqa: E402
from news_filter.nimble_client import NimbleClient, NimbleUnavailable  # noqa: E402
from news_filter.schema import (  # noqa: E402
    REGIME_QUESTIONS, SYMBOL_QUESTIONS, SchemaError, derive_regime, derive_symbol_features,
)
from news_filter.state import build_regime_state, build_symbol_state  # noqa: E402

DATA = ROOT / "tests" / "data" / "news_validation.jsonl"


def pct(values, q):
    if not values:
        return float("nan")
    values = sorted(values)
    return values[min(len(values) - 1, int(round(q * (len(values) - 1))))]


def context(row, now):
    items = [NewsItem(h["title"], "cryptopanic", now - timedelta(hours=h["hours_ago"])) for h in row["headlines"]]
    return NewsContext(fear_and_greed=row["fear_greed"], symbol_news=items)


async def run(args) -> int:
    rows = [json.loads(line) for line in DATA.read_text().splitlines() if line.strip()]
    if args.limit:
        rows = rows[: args.limit]
    client = NimbleClient(args.url, args.model, timeout_seconds=args.timeout, retries=0, cooldown_seconds=0)
    now = datetime.now(timezone.utc)

    results, latencies, failures = [], [], 0
    for row in rows:
        ctx = context(row, now)
        state, _ = build_symbol_state(row["symbol"], row["direction"], ctx, {}, 0.0001, 0.0005, now=now)
        started = time.monotonic()
        try:
            answers, _ = await client.ask(state, SYMBOL_QUESTIONS, cache_scope=f"val:{row['id']}")
            features = derive_symbol_features(answers, row["direction"])
            regime = None
            if "market_regime" in row["expected"]:
                r_state, _ = build_regime_state(ctx, now=now)
                r_answers, _ = await client.ask(r_state, REGIME_QUESTIONS, cache_scope=f"val-regime:{row['id']}")
                regime = derive_regime(r_answers.get("market_regime"))
        except (NimbleUnavailable, SchemaError) as e:
            failures += 1
            print(f"  [{row['id']}] FAILED: {e}", file=sys.stderr)
            continue
        latencies.append(time.monotonic() - started)
        results.append((row, features, regime))

    if not results:
        print("No successful responses - is the server reachable and the contract the one in nimble_client.py?")
        await client.close()
        return 2

    def acc(pred_correct):
        return f"{sum(pred_correct)}/{len(pred_correct)} = {sum(pred_correct) / len(pred_correct):.1%}"

    print(f"\nModel: {args.model}   server: {args.url}   examples ok: {len(results)}/{len(rows)}   failed: {failures}\n")
    print("Accuracy per field (top-1 / p>=0.5 for yes-no questions):")
    print(f"  adverse_event        {acc([(f['adverse_event_p'] >= 0.5) == r['expected']['adverse_event'] for r, f, _ in results])}")
    print(f"  event_type           {acc([f['event_type']['top'] == r['expected']['event_type'] for r, f, _ in results])}")
    print(f"  direction_bias       {acc([f['direction_bias']['top'] == r['expected']['direction_bias'] for r, f, _ in results])}")
    print(f"  direction_conflict   {acc([(f['direction_conflict_p'] >= 0.5) == r['expected']['direction_conflict'] for r, f, _ in results])}")
    rel = [((f['news_relevance']['expected'] >= 3) == (r['expected']['relevance'] == 'high')) for r, f, _ in results]
    print(f"  news_relevance       {acc(rel)}   (expected score >=3 <=> relevant)")
    macro = [(reg["top"] == r["expected"]["market_regime"]) for r, _, reg in results if "market_regime" in r["expected"] and reg]
    if macro:
        print(f"  market_regime        {acc(macro)}")

    pos = [f["adverse_event_p"] for r, f, _ in results if r["expected"]["adverse_event"]]
    neg = [f["adverse_event_p"] for r, f, _ in results if not r["expected"]["adverse_event"]]
    print("\np(adverse_event) distribution:")
    for name, vals in (("truly adverse", pos), ("not adverse  ", neg)):
        print(f"  {name} n={len(vals):3d}  mean={statistics.mean(vals):.3f}  p10={pct(vals, .1):.3f}  p50={pct(vals, .5):.3f}  p90={pct(vals, .9):.3f}")
    for thr in (0.5, 0.7, 0.9):
        tp = sum(p >= thr for p in pos)
        fp = sum(p >= thr for p in neg)
        print(f"  threshold {thr:.2f}: recall {tp}/{len(pos)} = {tp / max(len(pos), 1):.1%},  false blocks {fp}/{len(neg)} = {fp / max(len(neg), 1):.1%}")

    warns = sum(1 for _, f, _ in results if f["warnings"])
    fb = sum(1 for _, f, _ in results if f["fallbacks_used"])
    print(f"\nconsistency warnings on {warns}/{len(results)} answers, schema fallbacks on {fb}/{len(results)}")

    if args.bench:
        bench = []
        for i in range(args.bench):
            row = rows[i % len(rows)]
            ctx = context(row, now)
            state, _ = build_symbol_state(row["symbol"], row["direction"], ctx, {}, 0.0001, 0.0005, now=now)
            state += f"\n(bench {i})"  # defeat any server-side caching
            started = time.monotonic()
            try:
                await client.ask(state, SYMBOL_QUESTIONS, cache_scope=f"bench:{i}")
                bench.append(time.monotonic() - started)
            except NimbleUnavailable as e:
                print(f"  bench request {i} failed: {e}", file=sys.stderr)
        latencies = bench or latencies
    if latencies:
        print(f"\nLatency over {len(latencies)} requests: p50={pct(latencies, .5) * 1000:.0f} ms  p95={pct(latencies, .95) * 1000:.0f} ms  max={max(latencies) * 1000:.0f} ms  (target p95 < 1000 ms)")
    await client.close()
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", default="http://llm-server:11434")
    parser.add_argument("--model", default="nimble-v3:9b-q4_K_M")
    parser.add_argument("--timeout", type=float, default=10.0, help="per-request timeout; production uses NIMBLE_TIMEOUT_SECONDS=3")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--bench", type=int, default=0, help="extra latency run with N unique requests (use >= 50)")
    sys.exit(asyncio.run(run(parser.parse_args())))
