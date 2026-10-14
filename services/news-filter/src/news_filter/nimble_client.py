"""Async client for the Nimble decision model (``POST {NIMBLE_URL}/v1/systemone``).

!! The wire format below is the one described in ROADMAP.md (state text + typed questions in, probabilities per
!! option out). It has NOT been verified against a live server: llm-server was unreachable when this was written.
!! Everything format-specific lives in :func:`build_request` and :func:`parse_response`; if the real contract
!! differs, change those two functions (and the fake server in tests/fake_nimble.py) and nothing else.
"""

import asyncio
import hashlib
import json
import time
from typing import Any, Optional

import httpx

from shared.logger import get_logger

from news_filter.schema import SCHEMA_VERSION, Question

logger = get_logger(__name__)

ENDPOINT = "/v1/systemone"


class NimbleUnavailable(Exception):
    """Nimble could not give a usable answer (timeout, connection, HTTP error, malformed body, circuit open)."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


def build_request(model: str, state: str, questions: tuple[Question, ...]) -> dict[str, Any]:
    """Request body (assumed contract, see module docstring)."""
    return {
        "model": model,
        "state": state,
        "questions": [
            {"id": q.id, "type": q.type, "question": q.text, "options": list(q.options)} for q in questions
        ],
    }


def parse_response(body: Any, questions: tuple[Question, ...]) -> dict[str, dict[str, float]]:
    """Response -> {question_id: {option: probability}} (assumed contract, see module docstring).

    Assumed shape: ``{"answers": {"<id>": {"<option>": <probability>, ...}, ...}}``.
    Only structure is checked here; closed-set filtering/normalisation happens in schema.normalize.
    """
    if not isinstance(body, dict) or not isinstance(body.get("answers"), dict):
        raise NimbleUnavailable("malformed_response", "missing 'answers' object")
    answers = body["answers"]
    wanted = {q.id for q in questions}
    return {qid: probs for qid, probs in answers.items() if qid in wanted and isinstance(probs, dict)}


def cache_key(scope: str, model: str, state: str) -> str:
    digest = hashlib.sha1(f"{model}\n{state}".encode()).hexdigest()
    return f"nimble:ans:v{SCHEMA_VERSION}:{scope}:{digest}"


class NimbleClient:
    def __init__(
        self,
        url: str,
        model: str,
        timeout_seconds: float = 3.0,
        cache_ttl_seconds: int = 900,
        redis_client: Any = None,
        retries: int = 1,
        cooldown_seconds: float = 30.0,
        http_client: Optional[httpx.AsyncClient] = None,
    ):
        self.url = url.rstrip("/")
        self.model = model
        self.timeout = timeout_seconds
        self.cache_ttl = cache_ttl_seconds
        self.redis = redis_client
        self.retries = retries
        self.cooldown = cooldown_seconds
        self._http = http_client or httpx.AsyncClient(timeout=timeout_seconds)
        self._down_until = 0.0

    async def close(self) -> None:
        await self._http.aclose()

    async def _cache_get(self, key: str) -> Optional[dict]:
        if not self.redis:
            return None
        try:
            raw = await self.redis.get(key)
            return json.loads(raw) if raw else None
        except Exception:
            return None

    async def _cache_set(self, key: str, value: dict) -> None:
        if not self.redis:
            return
        try:
            await self.redis.setex(key, self.cache_ttl, json.dumps(value))
        except Exception:
            pass

    async def ask(
        self,
        state: str,
        questions: tuple[Question, ...],
        cache_scope: str,
    ) -> tuple[dict[str, dict[str, float]], bool]:
        """Returns (answers, from_cache). Raises NimbleUnavailable."""
        from shared.metrics import NIMBLE_REQUEST_DURATION_SECONDS, NIMBLE_UNAVAILABLE_TOTAL

        key = cache_key(cache_scope, self.model, state)
        cached = await self._cache_get(key)
        if cached is not None:
            return cached, True

        def unavailable(reason: str, detail: str = "") -> NimbleUnavailable:
            NIMBLE_UNAVAILABLE_TOTAL.labels(reason=reason).inc()
            return NimbleUnavailable(reason, detail)

        if time.monotonic() < self._down_until:
            raise unavailable("circuit_open")

        payload = build_request(self.model, state, questions)
        last: Optional[NimbleUnavailable] = None
        started = time.monotonic()
        for attempt in range(self.retries + 1):
            try:
                response = await self._http.post(f"{self.url}{ENDPOINT}", json=payload, timeout=self.timeout)
                if response.status_code >= 500:
                    last = NimbleUnavailable("http_5xx", str(response.status_code))
                    continue  # retry
                if response.status_code >= 400:
                    # contract/config problem: retrying will not help
                    last = NimbleUnavailable("http_4xx", f"{response.status_code} {response.text[:200]}")
                    break
                answers = parse_response(response.json(), questions)
                NIMBLE_REQUEST_DURATION_SECONDS.observe(time.monotonic() - started)
                await self._cache_set(key, answers)
                return answers, False
            except NimbleUnavailable as e:
                last = e
                break
            except httpx.TimeoutException as e:
                last = NimbleUnavailable("timeout", str(e) or type(e).__name__)
            except (httpx.TransportError, ValueError) as e:  # ValueError: body is not JSON
                last = NimbleUnavailable("connection_error" if isinstance(e, httpx.TransportError) else "malformed_response", str(e)[:200])
            await asyncio.sleep(0)  # yield between attempts

        NIMBLE_REQUEST_DURATION_SECONDS.observe(time.monotonic() - started)
        self._down_until = time.monotonic() + self.cooldown
        assert last is not None
        logger.warning("Nimble unavailable", reason=last.reason, detail=last.detail[:200], cooldown_seconds=self.cooldown)
        raise unavailable(last.reason, last.detail)
