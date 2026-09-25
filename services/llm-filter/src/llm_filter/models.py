"""Pydantic data models for LLM analysis and response validation."""

from typing import Any, Literal, Optional
from pydantic import BaseModel, Field


class LLMAnalysisResponse(BaseModel):
    """Structured response from Ollama Qwen3.5."""
    quality_score: int = Field(ge=1, le=10, description="Quality score from 1 to 10")
    recommendation: Literal["APPROVE", "REJECT", "ADJUST"]
    confidence_adjustment: int = Field(default=0, ge=-100, le=100, description="Confidence delta (-100% to +100%)")
    adjusted_sl: Optional[float] = Field(default=None, description="Suggested adjusted stop loss price")
    adjusted_tp: Optional[float] = Field(default=None, description="Suggested adjusted take profit price")
    reasoning: str = Field(description="Brief expert rationale in Russian")
    risks: list[str] = Field(default_factory=list, description="Key risks identified by the LLM in Russian")
    tags: list[str] = Field(default_factory=list, description="Descriptive tags (e.g. Trend_Following, Breakout)")


class EnrichedSignalResult(BaseModel):
    """Enriched signal result with LLM evaluation."""
    signal_id: int
    symbol: str
    direction: str
    confidence: float
    entry_price: float
    stop_loss: float
    take_profit: float
    risk_reward_ratio: float
    higher_tf_trend: Optional[str] = None
    funding_rate: Optional[float] = None
    technical_score: Optional[float] = None
    market_structure: Optional[dict[str, Any]] = None
    llm_grade: Optional[str] = None  # "A", "B", "C"
    llm_analysis: Optional[dict[str, Any]] = None
    llm_bypassed: bool = False
