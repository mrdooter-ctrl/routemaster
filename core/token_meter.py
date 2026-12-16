from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping


@dataclass(frozen=True)
class ModelRate:
    input_per_1m_usd: float
    output_per_1m_usd: float

    def compute_cost(self, tokens_in: int, tokens_out: int) -> float:
        safe_in = max(0, int(tokens_in))
        safe_out = max(0, int(tokens_out))
        cost = (safe_in / 1_000_000.0) * self.input_per_1m_usd + (
            safe_out / 1_000_000.0
        ) * self.output_per_1m_usd
        return round(cost, 6)


DEFAULT_RATES: dict[str, ModelRate] = {
    "rule_engine": ModelRate(0.0, 0.0),
    "fast_cloud": ModelRate(0.15, 0.60),
    "overflow_free": ModelRate(0.0, 0.0),
    "frontier_cloud": ModelRate(2.50, 10.00),
    "local_fallback": ModelRate(0.0, 0.0),
}


@dataclass
class TokenMeter:
    rates: Mapping[str, ModelRate] = field(default_factory=lambda: dict(DEFAULT_RATES))
    frontier_baseline_tier: str = "frontier_cloud"
    context_window_tokens: int = 32_768
    context_alert_ratio: float = 0.80

    total_tasks: int = 0
    total_tokens_in: int = 0
    total_tokens_out: int = 0
    total_actual_cost_usd: float = 0.0
    total_baseline_cost_usd: float = 0.0

    def estimate_tokens(self, text: str) -> int:
        if not text:
            return 0
        return max(1, (len(text) + 3) // 4)

    def check_context_budget(self, prompt: str, max_output_tokens: int) -> tuple[bool, float]:
        estimated_total = self.estimate_tokens(prompt) + max(0, int(max_output_tokens))
        ratio = estimated_total / float(max(1, self.context_window_tokens))
        return (ratio <= self.context_alert_ratio, round(ratio, 4))

    def price_call(self, tier: str, tokens_in: int, tokens_out: int) -> tuple[float, float]:
        tier_rate = self.rates.get(tier, ModelRate(0.0, 0.0))
        baseline_rate = self.rates.get(
            self.frontier_baseline_tier, DEFAULT_RATES["frontier_cloud"]
        )
        return (
            tier_rate.compute_cost(tokens_in, tokens_out),
            baseline_rate.compute_cost(tokens_in, tokens_out),
        )

    def record(self, tier: str, tokens_in: int, tokens_out: int) -> tuple[float, float]:
        actual, baseline = self.price_call(tier, tokens_in, tokens_out)
        self.total_tasks += 1
        self.total_tokens_in += max(0, int(tokens_in))
        self.total_tokens_out += max(0, int(tokens_out))
        self.total_actual_cost_usd = round(self.total_actual_cost_usd + actual, 6)
        self.total_baseline_cost_usd = round(self.total_baseline_cost_usd + baseline, 6)
        return actual, baseline

    def summary(self) -> dict[str, float | int]:
        saved = round(max(0.0, self.total_baseline_cost_usd - self.total_actual_cost_usd), 6)
        savings_pct = (
            round((saved / self.total_baseline_cost_usd) * 100.0, 2)
            if self.total_baseline_cost_usd > 0
            else 0.0
        )
        return {
            "total_tasks": self.total_tasks,
            "total_tokens_in": self.total_tokens_in,
            "total_tokens_out": self.total_tokens_out,
            "actual_cost_usd": self.total_actual_cost_usd,
            "baseline_frontier_cost_usd": self.total_baseline_cost_usd,
            "saved_usd": saved,
            "savings_pct": savings_pct,
        }
