from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Protocol

from .schemas import RouteDecision, TaskSpec, TierName
from .token_meter import TokenMeter


class ProviderError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        auth_required: bool = False,
        timed_out: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.auth_required = auth_required
        self.timed_out = timed_out


@dataclass
class AdapterResponse:
    output: str
    provider: str
    model: str
    tokens_in: int
    tokens_out: int


class TierAdapter(Protocol):
    tier: TierName
    provider: str
    model: str

    def invoke(self, task: TaskSpec) -> AdapterResponse: ...


@dataclass
class CircuitState:
    consecutive_failures: int = 0
    opened_until: float = 0.0
    auth_blocked: bool = False
    last_error: str = ""


@dataclass
class RouterConfig:
    tier_order: list[TierName] = field(
        default_factory=lambda: [
            "rule_engine",
            "fast_cloud",
            "overflow_free",
            "frontier_cloud",
            "local_fallback",
        ]
    )
    failure_threshold: int = 2
    cooldown_seconds: float = 60.0
    enforce_context_ceiling: bool = True


class RouteMaster:
    def __init__(
        self,
        adapters: dict[TierName, TierAdapter],
        *,
        meter: TokenMeter | None = None,
        config: RouterConfig | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.adapters = adapters
        self.meter = meter or TokenMeter()
        self.config = config or RouterConfig()
        self._clock = clock
        self._circuits: dict[TierName, CircuitState] = {
            tier: CircuitState() for tier in self.config.tier_order
        }
        self._idempotency_cache: dict[str, RouteDecision] = {}

    def circuit_status(self) -> dict[TierName, dict[str, object]]:
        now = self._clock()
        return {
            tier: {
                "open": state.auth_blocked or now < state.opened_until,
                "auth_blocked": state.auth_blocked,
                "consecutive_failures": state.consecutive_failures,
                "last_error": state.last_error,
            }
            for tier, state in self._circuits.items()
        }

    def reset_circuit(self, tier: TierName) -> None:
        self._circuits[tier] = CircuitState()

    def _candidate_tiers(self, complexity: str) -> list[TierName]:
        order = list(self.config.tier_order)
        if complexity == "low":
            return order
        if complexity == "medium":
            return [t for t in order if t != "rule_engine"]
        preferred: list[TierName] = [
            "frontier_cloud",
            "overflow_free",
            "fast_cloud",
            "local_fallback",
        ]
        return [t for t in preferred if t in order]

    def route(self, task: TaskSpec) -> RouteDecision:
        if task.idempotency_key in self._idempotency_cache:
            cached = self._idempotency_cache[task.idempotency_key]
            return RouteDecision(
                task_id=task.task_id,
                selected_tier=cached.selected_tier,
                provider=cached.provider,
                model=cached.model,
                fallback_hops=cached.fallback_hops,
                latency_ms=0,
                tokens_in=cached.tokens_in,
                tokens_out=cached.tokens_out,
                estimated_cost_usd=cached.estimated_cost_usd,
                baseline_frontier_cost_usd=cached.baseline_frontier_cost_usd,
                status=cached.status,
                output=cached.output,
                metadata={**cached.metadata, "idempotent_replay": True},
            )

        within_budget, ratio = self.meter.check_context_budget(task.prompt, task.max_tokens)
        if self.config.enforce_context_ceiling and not within_budget:
            return RouteDecision(
                task_id=task.task_id,
                selected_tier="rule_engine",
                provider="guardrail",
                model="context-ceiling-guard",
                fallback_hops=0,
                latency_ms=0,
                tokens_in=self.meter.estimate_tokens(task.prompt),
                tokens_out=0,
                estimated_cost_usd=0.0,
                baseline_frontier_cost_usd=0.0,
                status="FAILED",
                output="",
                metadata={
                    "error": f"Context utilization {ratio:.0%} exceeds {self.meter.context_alert_ratio:.0%} ceiling"
                },
            )

        candidates = self._candidate_tiers(task.complexity)
        hops = 0
        errors: list[str] = []
        any_auth_required = False
        any_circuit_open = False

        for tier in candidates:
            adapter = self.adapters.get(tier)
            if adapter is None:
                continue

            state = self._circuits.setdefault(tier, CircuitState())
            now = self._clock()
            if state.auth_blocked:
                any_auth_required = True
                errors.append(f"{tier}: AUTH_REQUIRED (blocked)")
                continue
            if now < state.opened_until:
                any_circuit_open = True
                errors.append(f"{tier}: CIRCUIT_OPEN")
                continue

            t0 = self._clock()
            try:
                resp = adapter.invoke(task)
            except ProviderError as exc:
                state.last_error = str(exc)
                if exc.status_code == 400:
                    failed = RouteDecision(
                        task_id=task.task_id,
                        selected_tier=tier,
                        provider=adapter.provider,
                        model=adapter.model,
                        fallback_hops=hops,
                        latency_ms=int((self._clock() - t0) * 1000),
                        tokens_in=0,
                        tokens_out=0,
                        estimated_cost_usd=0.0,
                        baseline_frontier_cost_usd=0.0,
                        status="FAILED",
                        output="",
                        metadata={"error": f"HTTP 400 fail-fast: {exc}"},
                    )
                    self._idempotency_cache[task.idempotency_key] = failed
                    return failed

                if exc.auth_required:
                    state.auth_blocked = True
                    any_auth_required = True
                    errors.append(f"{tier}: AUTH_REQUIRED ({exc})")
                    hops += 1
                    continue

                if exc.status_code == 429:
                    errors.append(f"{tier}: 429 rate_limited ({exc})")
                    hops += 1
                    continue

                state.consecutive_failures += 1
                if state.consecutive_failures >= self.config.failure_threshold:
                    state.opened_until = self._clock() + self.config.cooldown_seconds
                errors.append(f"{tier}: {exc}")
                hops += 1
                continue

            state.consecutive_failures = 0
            state.opened_until = 0.0
            latency_ms = max(0, int((self._clock() - t0) * 1000))
            actual_cost, baseline_cost = self.meter.record(
                tier, resp.tokens_in, resp.tokens_out
            )
            decision = RouteDecision(
                task_id=task.task_id,
                selected_tier=tier,
                provider=resp.provider,
                model=resp.model,
                fallback_hops=hops,
                latency_ms=latency_ms,
                tokens_in=resp.tokens_in,
                tokens_out=resp.tokens_out,
                estimated_cost_usd=actual_cost,
                baseline_frontier_cost_usd=baseline_cost,
                status="DONE",
                output=resp.output,
                metadata={"errors_before_success": errors} if errors else {},
            )
            self._idempotency_cache[task.idempotency_key] = decision
            return decision

        terminal_status = (
            "AUTH_REQUIRED"
            if any_auth_required and not any_circuit_open
            else ("CIRCUIT_OPEN" if any_circuit_open else "FAILED")
        )
        return RouteDecision(
            task_id=task.task_id,
            selected_tier=candidates[-1] if candidates else "local_fallback",
            provider="none",
            model="none",
            fallback_hops=hops,
            latency_ms=0,
            tokens_in=0,
            tokens_out=0,
            estimated_cost_usd=0.0,
            baseline_frontier_cost_usd=0.0,
            status=terminal_status,
            output="",
            metadata={"errors": errors},
        )
