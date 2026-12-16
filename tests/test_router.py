from __future__ import annotations

from core.router import AdapterResponse, ProviderError, RouterConfig, RouteMaster
from core.schemas import TaskSpec, TierName
from core.token_meter import TokenMeter


class StubAdapter:
    def __init__(self, tier: TierName, provider: str, model: str, fn) -> None:
        self.tier = tier
        self.provider = provider
        self.model = model
        self.fn = fn
        self.calls = 0

    def invoke(self, task: TaskSpec) -> AdapterResponse:
        self.calls += 1
        out = self.fn(task, self.calls)
        if isinstance(out, Exception):
            raise out
        return out


def test_429_fails_over_without_opening_circuit() -> None:
    fast = StubAdapter(
        "fast_cloud", "azure", "gpt-4o-mini", lambda t, c: ProviderError("429", status_code=429)
    )
    local = StubAdapter(
        "local_fallback",
        "ollama",
        "gemma4-e4b-local",
        lambda t, c: AdapterResponse("OK", "ollama", "gemma4-e4b-local", 500, 200),
    )
    router = RouteMaster({"fast_cloud": fast, "local_fallback": local})
    res = router.route(TaskSpec("t1", "k1", "medium", "test prompt"))
    assert res.status == "DONE"
    assert res.selected_tier == "local_fallback"
    assert router.circuit_status()["fast_cloud"]["open"] is False
    assert router.circuit_status()["fast_cloud"]["consecutive_failures"] == 0
    assert local.calls == 1


def test_400_fails_fast_without_cascading_to_backup_tiers() -> None:
    fast = StubAdapter(
        "fast_cloud",
        "azure",
        "gpt-4o-mini",
        lambda t, c: ProviderError("invalid request", status_code=400),
    )
    local = StubAdapter(
        "local_fallback",
        "ollama",
        "gemma4-e4b-local",
        lambda t, c: AdapterResponse("OK", "ollama", "gemma4-e4b-local", 10, 5),
    )
    router = RouteMaster({"fast_cloud": fast, "local_fallback": local})

    res = router.route(TaskSpec("t400", "k400", "medium", "test prompt"))

    assert res.status == "FAILED"
    assert res.selected_tier == "fast_cloud"
    assert res.fallback_hops == 0
    assert fast.calls == 1
    assert local.calls == 0
    assert router.circuit_status()["fast_cloud"]["consecutive_failures"] == 0


def test_5xx_opens_circuit_until_cooldown_then_recovers() -> None:
    now = [0.0]

    def fail_twice_then_succeed(task: TaskSpec, call: int) -> AdapterResponse | ProviderError:
        if call <= 2:
            return ProviderError("upstream unavailable", status_code=503)
        return AdapterResponse("recovered", "azure", "gpt-4o-mini", 10, 5)

    fast = StubAdapter("fast_cloud", "azure", "gpt-4o-mini", fail_twice_then_succeed)
    router = RouteMaster(
        {"fast_cloud": fast},
        config=RouterConfig(
            tier_order=["fast_cloud"], failure_threshold=2, cooldown_seconds=10
        ),
        clock=lambda: now[0],
    )

    first = router.route(TaskSpec("t501", "k501", "medium", "test prompt"))
    second = router.route(TaskSpec("t502", "k502", "medium", "test prompt"))

    assert first.status == "FAILED"
    assert second.status == "FAILED"
    assert fast.calls == 2
    assert router.circuit_status()["fast_cloud"]["open"] is True
    assert router.circuit_status()["fast_cloud"]["consecutive_failures"] == 2

    during_cooldown = router.route(
        TaskSpec("t503", "k503", "medium", "test prompt")
    )
    assert during_cooldown.status == "CIRCUIT_OPEN"
    assert fast.calls == 2

    now[0] = 10.0
    recovered = router.route(TaskSpec("t504", "k504", "medium", "test prompt"))

    assert recovered.status == "DONE"
    assert fast.calls == 3
    assert router.circuit_status()["fast_cloud"]["open"] is False
    assert router.circuit_status()["fast_cloud"]["consecutive_failures"] == 0


def test_auth_required_blocks_only_affected_tier_until_reset() -> None:
    def require_auth_once(task: TaskSpec, call: int) -> AdapterResponse | ProviderError:
        if call == 1:
            return ProviderError("sign in required", auth_required=True)
        return AdapterResponse("fast response", "azure", "gpt-4o-mini", 10, 5)

    fast = StubAdapter("fast_cloud", "azure", "gpt-4o-mini", require_auth_once)
    local = StubAdapter(
        "local_fallback",
        "ollama",
        "gemma4-e4b-local",
        lambda t, c: AdapterResponse("local response", "ollama", "gemma4-e4b-local", 10, 5),
    )
    router = RouteMaster(
        {"fast_cloud": fast, "local_fallback": local},
        config=RouterConfig(tier_order=["fast_cloud", "local_fallback"]),
    )

    first = router.route(TaskSpec("ta1", "ka1", "medium", "test prompt"))
    assert first.status == "DONE"
    assert first.selected_tier == "local_fallback"
    assert router.circuit_status()["fast_cloud"]["auth_blocked"] is True
    assert router.circuit_status()["local_fallback"]["auth_blocked"] is False

    second = router.route(TaskSpec("ta2", "ka2", "medium", "test prompt"))
    assert second.selected_tier == "local_fallback"
    assert fast.calls == 1
    assert local.calls == 2

    router.reset_circuit("fast_cloud")
    third = router.route(TaskSpec("ta3", "ka3", "medium", "test prompt"))
    assert third.selected_tier == "fast_cloud"
    assert fast.calls == 2
    assert router.circuit_status()["fast_cloud"]["auth_blocked"] is False


def test_idempotency_replay_returns_cached_decision_without_invoking_adapter() -> None:
    local = StubAdapter(
        "local_fallback",
        "ollama",
        "gemma4-e4b-local",
        lambda t, c: AdapterResponse("cached output", "ollama", "gemma4-e4b-local", 10, 5),
    )
    router = RouteMaster(
        {"local_fallback": local},
        config=RouterConfig(tier_order=["local_fallback"]),
    )

    first = router.route(TaskSpec("tid-first", "same-key", "medium", "test prompt"))
    replay = router.route(TaskSpec("tid-replay", "same-key", "medium", "different prompt"))

    assert first.status == "DONE"
    assert replay.task_id == "tid-replay"
    assert replay.selected_tier == first.selected_tier
    assert replay.output == first.output
    assert replay.latency_ms == 0
    assert replay.metadata["idempotent_replay"] is True
    assert local.calls == 1


def test_context_budget_over_80_percent_is_blocked_before_adapter_invocation() -> None:
    local = StubAdapter(
        "local_fallback",
        "ollama",
        "gemma4-e4b-local",
        lambda t, c: AdapterResponse("should not run", "ollama", "gemma4-e4b-local", 10, 5),
    )
    router = RouteMaster(
        {"local_fallback": local},
        meter=TokenMeter(context_window_tokens=1000),
        config=RouterConfig(tier_order=["local_fallback"]),
    )

    res = router.route(
        TaskSpec("t-budget", "k-budget", "medium", "x" * 404, max_tokens=700)
    )

    assert res.status == "FAILED"
    assert res.provider == "guardrail"
    assert "exceeds 80% ceiling" in res.metadata["error"]
    assert local.calls == 0
