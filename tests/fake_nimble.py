"""Fake Nimble server for tests, compose e2e and scripts/validate_nimble.py dry runs.

It implements the *assumed* contract from ROADMAP.md (see news_filter/nimble_client.py) with a keyword heuristic.
It proves our plumbing, NOT the model's quality. Usage:  python tests/fake_nimble.py --port 11434
"""

import argparse
import json
import os
import re
import time
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ADVERSE = [
    (re.compile(r"hack|exploit|drain|stolen|breach|rug ?pull", re.I), "hack", 0.95),
    (re.compile(r"delist", re.I), "delisting", 0.90),
    (re.compile(r"lawsuit|sued|charges|sec |injunction|subpoena", re.I), "regulatory", 0.80),
    (re.compile(r"withdrawals? (halted|suspended)|halts? withdrawals?", re.I), "exploit", 0.85),
]
POSITIVE = [
    (re.compile(r"will list|lists|listing", re.I), "listing"),
    (re.compile(r"partnership|partners with|integrat", re.I), "partnership"),
    (re.compile(r"upgrade|mainnet|v2|hard fork", re.I), "upgrade"),
]


def _dist(options, top, p_top):
    rest = (1.0 - p_top) / max(len(options) - 1, 1)
    return {o: (p_top if o == top else rest) for o in options}


def answer(request: dict) -> dict:
    """{"answers": {question_id: {option: probability}}} for a request built by nimble_client.build_request."""
    state = request.get("state", "")
    news = state.split("News window", 1)[-1]
    event, adverse_p, bias = "none", 0.03, "neutral"
    for pattern, kind, p in ADVERSE:
        if pattern.search(news):
            event, adverse_p, bias = kind, p, "bearish"
            break
    else:
        for pattern, kind in POSITIVE:
            if pattern.search(news):
                event, bias = kind, "bullish"
                break
        else:
            if re.search(r"news about|announcements", news, re.I):
                event = "noise"
    direction = "short" if "Planned trade: SHORT" in state else "long"
    conflict_p = 0.9 if (bias == "bearish" and direction == "long") or (bias == "bullish" and direction == "short") else 0.05
    relevant = event not in ("none", "noise")
    out = {}
    for q in request.get("questions", []):
        opts = q["options"]
        if q["id"] == "adverse_event":
            out["adverse_event"] = {"yes": adverse_p, "no": 1 - adverse_p}
        elif q["id"] == "event_type":
            out["event_type"] = _dist(opts, event, 0.8)
        elif q["id"] == "direction_bias":
            out["direction_bias"] = _dist(opts, bias, 0.8)
        elif q["id"] == "direction_conflict":
            out["direction_conflict"] = {"yes": conflict_p, "no": 1 - conflict_p}
        elif q["id"] == "market_regime":
            fear = re.search(r"Fear & Greed index: (\d+)", state)
            value = int(fear.group(1)) if fear else 50
            out["market_regime"] = _dist(opts, "risk_off" if value < 30 else ("risk_on" if value > 70 else "neutral"), 0.7)
        elif q["id"] == "news_relevance":
            out["news_relevance"] = _dist(opts, "5" if relevant else "1", 0.7)
    return {"answers": out}


def cryptopanic_payload(currencies: str | None) -> dict:
    """Fake CryptoPanic feed. FAKE_HACK_ASSETS=ETH,SOL -> a hack headline for those assets, noise for the rest."""
    hack_assets = {a.strip().upper() for a in os.environ.get("FAKE_HACK_ASSETS", "").split(",") if a.strip()}
    now = datetime.now(timezone.utc).isoformat()
    asset = (currencies or "").upper()
    if asset and asset in hack_assets:
        title = f"{asset} protocol hacked: attacker drained $120M from the bridge"
    elif asset:
        title = f"{asset} trading volume steady, no notable developments"
    else:
        title = "Crypto market consolidates ahead of macro data"
    return {"results": [{"title": title, "published_at": now}]}


def make_handler(delay: float = 0.0, fail_status: int = 0, log: list | None = None):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
            if log is not None:
                log.append(body)
            if delay:
                time.sleep(delay)
            if self.path != "/v1/systemone":
                self.send_response(404)
                self.end_headers()
                return
            if fail_status:
                self.send_response(fail_status)
                self.end_headers()
                return
            data = json.dumps(answer(body)).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):  # noqa: N802  (fake CryptoPanic)
            url = urlparse(self.path)
            if not url.path.startswith("/api/v1/posts"):
                self.send_response(404)
                self.end_headers()
                return
            currencies = parse_qs(url.query).get("currencies", [None])[0]
            data = json.dumps(cryptopanic_payload(currencies)).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):  # silence
            pass

    return Handler


def serve(port: int = 0, **kwargs) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1" if port else "127.0.0.1", port), make_handler(**kwargs))
    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=11434)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--delay", type=float, default=0.0)
    args = parser.parse_args()
    ThreadingHTTPServer((args.host, args.port), make_handler(delay=args.delay)).serve_forever()
