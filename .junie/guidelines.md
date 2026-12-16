# AGENTS.md — RouteMaster Router Repository Guidelines

## Architecture & Invariants
- Keep `core/` free of third-party SDK lock-in; all external providers must implement `TierAdapter` (`core/router.py`).
- Preserve error-aware circuit breaker semantics:
  - `status_code == 400` -> fail-fast (`FAILED`) without cascading to backup tiers.
  - `status_code == 429` -> fail over to the next tier without opening the circuit breaker.
  - `auth_required=True` -> mark tier `auth_blocked` until explicit reset.
  - `5xx` or timeouts -> increment `consecutive_failures` and open circuit after `failure_threshold`.
- Enforce the 80% context-budget ceiling in `TokenMeter.check_context_budget` before invoking remote tiers.
- Never commit real API keys, Chrome profile paths, or local workstation paths.

## Verification Command
Run `.venv/bin/pytest -v` before completing any code edit.
