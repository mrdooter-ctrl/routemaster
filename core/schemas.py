from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

TierName = Literal[
    "rule_engine",
    "fast_cloud",
    "overflow_free",
    "frontier_cloud",
    "local_fallback",
]


@dataclass
class TaskSpec:
    task_id: str
    idempotency_key: str
    complexity: Literal["low", "medium", "high"]
    prompt: str
    max_tokens: int = 800


@dataclass
class RouteDecision:
    task_id: str
    selected_tier: TierName
    provider: str
    model: str
    fallback_hops: int
    latency_ms: int
    tokens_in: int
    tokens_out: int
    estimated_cost_usd: float
    baseline_frontier_cost_usd: float
    status: Literal["DONE", "AUTH_REQUIRED", "CIRCUIT_OPEN", "FAILED"]
    output: str
    metadata: dict[str, Any] = field(default_factory=dict)
