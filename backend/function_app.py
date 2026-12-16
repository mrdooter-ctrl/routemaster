from __future__ import annotations

import json
import os
import uuid
from dataclasses import asdict
from typing import Any

import azure.functions as func

from core.router import AdapterResponse, ProviderError, RouterConfig, RouteMaster
from core.schemas import RouteDecision, TaskSpec, TierName
from core.token_meter import TokenMeter

app = func.FunctionApp(http_auth_level=func.AuthLevel.ANONYMOUS)


def _cors_headers() -> dict[str, str]:
    origin = os.getenv("CORS_ALLOWED_ORIGINS", "*")
    return {
        "Access-Control-Allow-Origin": origin,
        "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type, Authorization, X-Requested-With",
        "Access-Control-Max-Age": "86400",
    }


def _preflight_response() -> func.HttpResponse:
    return func.HttpResponse(status_code=204, headers=_cors_headers())


class DemoSandboxAdapter:
    """Safe, deterministic/simulated adapter for public demos without exposing private quotas."""

    def __init__(self, tier: TierName, provider: str, model: str, cost_factor: float = 1.0) -> None:
        self.tier = tier
        self.provider = provider
        self.model = model
        self.cost_factor = cost_factor

    def invoke(self, task: TaskSpec) -> AdapterResponse:
        prompt_lower = task.prompt.lower()
        if "force_400" in prompt_lower:
            raise ProviderError("Simulated 400 invalid request payload", status_code=400)
        if "force_429" in prompt_lower:
            raise ProviderError("Simulated 429 rate limit exceeded", status_code=429)
        if "force_503" in prompt_lower:
            raise ProviderError("Simulated 503 upstream timeout", status_code=503, timed_out=True)
        if "force_auth" in prompt_lower:
            raise ProviderError("Simulated session/auth expired", auth_required=True)

        tokens_in = max(50, len(task.prompt) // 4)
        tokens_out = min(task.max_tokens, 180)
        return AdapterResponse(
            output=f"[{self.tier}/{self.provider}:{self.model}] Processed task {task.task_id}: {task.prompt[:120]}",
            provider=self.provider,
            model=self.model,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
        )


def _build_router() -> RouteMaster:
    adapters: dict[TierName, Any] = {
        "rule_engine": DemoSandboxAdapter("rule_engine", "rules", "deterministic-v1"),
        "fast_cloud": DemoSandboxAdapter("fast_cloud", "azure-openai", os.getenv("AZURE_OPENAI_DEPLOYMENT_FAST", "gpt-4o-mini")),
        "overflow_free": DemoSandboxAdapter("overflow_free", "groq-free", "qwen3.8-27b"),
        "frontier_cloud": DemoSandboxAdapter("frontier_cloud", "azure-openai", os.getenv("AZURE_OPENAI_DEPLOYMENT_REASONING", "gpt-4o")),
        "local_fallback": DemoSandboxAdapter("local_fallback", "ollama-local", "gemma4-e4b-local"),
    }
    return RouteMaster(
        adapters=adapters,
        meter=TokenMeter(),
        config=RouterConfig(failure_threshold=2, cooldown_seconds=60.0),
    )


ROUTER = _build_router()
RECENT_DECISIONS: list[dict[str, Any]] = []


def _json_response(payload: dict[str, Any], status_code: int = 200) -> func.HttpResponse:
    return func.HttpResponse(
        body=json.dumps(payload, indent=2),
        status_code=status_code,
        mimetype="application/json",
        headers=_cors_headers(),
    )


@app.route(route="route", methods=["POST", "OPTIONS"])
def route_task(req: func.HttpRequest) -> func.HttpResponse:
    if req.method == "OPTIONS":
        return _preflight_response()

    try:
        body = req.get_json()
    except ValueError:
        return _json_response({"error": "Invalid JSON payload"}, status_code=400)

    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        return _json_response({"error": "Field 'prompt' is required"}, status_code=400)

    complexity = body.get("complexity", "medium")
    if complexity not in {"low", "medium", "high"}:
        complexity = "medium"

    task_id = str(body.get("task_id") or f"task-{uuid.uuid4().hex[:8]}")
    idem_key = str(body.get("idempotency_key") or task_id)
    max_tokens = int(body.get("max_tokens") or 800)

    spec = TaskSpec(
        task_id=task_id,
        idempotency_key=idem_key,
        complexity=complexity,  # type: ignore[arg-type]
        prompt=prompt,
        max_tokens=max_tokens,
    )
    decision: RouteDecision = ROUTER.route(spec)
    record = asdict(decision)
    RECENT_DECISIONS.append(record)
    if len(RECENT_DECISIONS) > 50:
        del RECENT_DECISIONS[:-50]

    return _json_response({"decision": record, "finops": ROUTER.meter.summary()})


@app.route(route="telemetry", methods=["GET", "OPTIONS"])
def telemetry(req: func.HttpRequest) -> func.HttpResponse:
    if req.method == "OPTIONS":
        return _preflight_response()

    return _json_response(
        {
            "finops": ROUTER.meter.summary(),
            "circuits": ROUTER.circuit_status(),
            "recent_decisions": RECENT_DECISIONS[-15:],
        }
    )


@app.route(route="simulate-outage", methods=["POST", "OPTIONS"])
def simulate_outage(req: func.HttpRequest) -> func.HttpResponse:
    if req.method == "OPTIONS":
        return _preflight_response()

    try:
        body = req.get_json()
    except ValueError:
        body = {}

    action = str(body.get("action") or "reset").lower()
    tier = str(body.get("tier") or "fast_cloud")

    if action == "reset":
        if tier in ROUTER._circuits:
            ROUTER.reset_circuit(tier)  # type: ignore[arg-type]
            return _json_response({"status": "reset", "tier": tier, "circuits": ROUTER.circuit_status()})
        for t in list(ROUTER._circuits.keys()):
            ROUTER.reset_circuit(t)
        return _json_response({"status": "reset_all", "circuits": ROUTER.circuit_status()})

    if action == "trip" and tier in ROUTER._circuits:
        state = ROUTER._circuits[tier]  # type: ignore[arg-type]
        state.consecutive_failures = ROUTER.config.failure_threshold
        state.opened_until = ROUTER._clock() + ROUTER.config.cooldown_seconds
        state.last_error = "Simulated circuit trip via /api/simulate-outage"
        return _json_response({"status": "tripped", "tier": tier, "circuits": ROUTER.circuit_status()})

    return _json_response({"error": "Unsupported action or tier"}, status_code=400)
