"""Ollama client with caching, timeouts, retry and fallback bypass."""

import json
import time
from datetime import datetime, timezone
from typing import Any, Optional

import httpx
import redis.asyncio as aioredis
from shared.logger import get_logger

from llm_filter.config import LLMFilterConfig
from llm_filter.models import LLMAnalysisResponse
from llm_filter.prompt_builder import SYSTEM_PROMPT, build_analysis_prompt

logger = get_logger(__name__)


class OllamaClient:
    """Asynchronous client for local Ollama server."""

    def __init__(self, config: LLMFilterConfig, redis_client: Optional[aioredis.Redis] = None):
        self.config = config
        self.redis = redis_client
        self.base_url = config.ollama_url.rstrip("/")
        self.model = config.llm_model
        self.timeout = config.llm_timeout_seconds
        self.cache_ttl = config.llm_cache_ttl_seconds

    def _get_cache_key(self, symbol: str, direction: str) -> str:
        """Construct 30-minute bucketed cache key."""
        # 30-minute window timestamp bucket
        now_ts = int(time.time())
        bucket = now_ts // (30 * 60)
        return f"llm_cache:{symbol.upper()}:{direction.lower()}:{bucket}"

    async def get_cached_analysis(self, symbol: str, direction: str) -> Optional[LLMAnalysisResponse]:
        """Retrieve cached analysis if available."""
        if not self.redis:
            return None
        try:
            key = self._get_cache_key(symbol, direction)
            data = await self.redis.get(key)
            if data:
                parsed = json.loads(data)
                logger.info("LLM cache hit", symbol=symbol, direction=direction)
                return LLMAnalysisResponse.model_validate(parsed)
        except Exception as e:
            logger.warning("Redis cache read error", error=str(e))
        return None

    async def save_cached_analysis(self, symbol: str, direction: str, analysis: LLMAnalysisResponse) -> None:
        """Store valid analysis in Redis cache."""
        if not self.redis:
            return
        try:
            key = self._get_cache_key(symbol, direction)
            await self.redis.setex(key, self.cache_ttl, analysis.model_dump_json())
        except Exception as e:
            logger.warning("Redis cache write error", error=str(e))

    async def health_check(self) -> bool:
        """Check if Ollama server is reachable and model is available."""
        url = f"{self.base_url}/api/tags"
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(url)
                if resp.status_code == 200:
                    data = resp.json()
                    models = [m.get("name") for m in data.get("models", [])]
                    is_ready = any(self.model in m for m in models)
                    if self.redis:
                        await self.redis.set(
                            "llm_health",
                            json.dumps({
                                "status": "online" if is_ready else "model_missing",
                                "model": self.model,
                                "timestamp": datetime.now(timezone.utc).isoformat(),
                            }),
                            ex=120,
                        )
                    return is_ready
        except Exception as e:
            logger.warning("Ollama health check failed", error=str(e), url=url)
            if self.redis:
                try:
                    await self.redis.set(
                        "llm_health",
                        json.dumps({
                            "status": "offline",
                            "error": str(e),
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                        }),
                        ex=120,
                    )
                except Exception:
                    pass
        return False

    async def analyze_signal(self, signal_data: dict[str, Any]) -> Optional[LLMAnalysisResponse]:
        """
        Analyze trading signal with Ollama Qwen3.5.
        Returns validated LLMAnalysisResponse or None (indicating fallback bypass).
        """
        symbol = signal_data.get("symbol", "UNKNOWN")
        direction = signal_data.get("direction", "long")

        # 1. Check Redis cache
        cached = await self.get_cached_analysis(symbol, direction)
        if cached:
            return cached

        prompt = build_analysis_prompt(signal_data)
        chat_url = f"{self.base_url}/api/chat"

        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            "format": "json",
            "think": False,
            "stream": False,
            "options": {
                "temperature": 0.2,
                "num_predict": 512,
            },
        }

        # Attempt call with 1 retry on timeout / JSON decode failure
        for attempt in (1, 2):
            timeout = self.timeout if attempt == 1 else 10.0
            try:
                start_time = time.monotonic()
                async with httpx.AsyncClient(timeout=timeout) as client:
                    resp = await client.post(chat_url, json=payload)

                elapsed = time.monotonic() - start_time
                if resp.status_code == 200:
                    resp_data = resp.json()
                    content = resp_data.get("message", {}).get("content", "")
                    clean_content = content.strip()
                    # Strip any markdown code fence if present
                    if clean_content.startswith("```json"):
                        clean_content = clean_content[7:]
                    if clean_content.startswith("```"):
                        clean_content = clean_content[3:]
                    if clean_content.endswith("```"):
                        clean_content = clean_content[:-3]
                    clean_content = clean_content.strip()

                    parsed_json = json.loads(clean_content)
                    validated = LLMAnalysisResponse.model_validate(parsed_json)

                    logger.info(
                        "LLM analysis completed",
                        symbol=symbol,
                        score=validated.quality_score,
                        recommendation=validated.recommendation,
                        elapsed_seconds=round(elapsed, 2),
                        attempt=attempt,
                    )

                    # Cache successful result
                    await self.save_cached_analysis(symbol, direction, validated)
                    return validated
                else:
                    logger.warning(
                        "Ollama returned non-200 status",
                        status=resp.status_code,
                        body=resp.text[:200],
                        attempt=attempt,
                    )
            except httpx.TimeoutException:
                logger.warning("Ollama request timed out", timeout=timeout, attempt=attempt, symbol=symbol)
            except json.JSONDecodeError as jde:
                logger.warning("Ollama response is not valid JSON", error=str(jde), attempt=attempt)
            except Exception as ex:
                logger.error("Error during Ollama inference call", error=str(ex), attempt=attempt)

        # Fallback to bypass
        logger.warning("All LLM analysis attempts failed — falling back to bypass mode", symbol=symbol)
        return None
