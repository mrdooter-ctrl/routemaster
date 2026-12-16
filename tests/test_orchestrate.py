from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import orchestrate  # noqa: E402


@pytest.fixture
def isolated_orchestrator(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    state_dir = tmp_path / ".routemaster"
    state_file = state_dir / "state.json"
    handoff_file = state_dir / "HANDOFF.md"
    local_cfg = state_dir / "orchestrator.local.json"
    default_cfg = tmp_path / "orchestrator.example.json"

    default_cfg.write_text(
        json.dumps(
            {
                "default_primary": "antigravity",
                "rotation_order": ["antigravity", "claude", "codex", "local"],
                "agents": {
                    "antigravity": {"command": "agy", "cooldown_minutes": 180},
                    "claude": {"command": "claude", "cooldown_minutes": 300},
                    "codex": {"command": "codex", "cooldown_minutes": 180},
                    "local": {"command": "ollama run qwen2.5:14b", "cooldown_minutes": 0},
                },
            }
        ),
        encoding="utf-8",
    )

    state_dir.mkdir(parents=True, exist_ok=True)
    local_cfg.write_text(
        json.dumps(
            {
                "default_primary": "antigravity",
                "rotation_order": ["antigravity", "local"],
                "agents": {
                    "antigravity": {"command": "agy", "cooldown_minutes": 180},
                    "local": {
                        "command": "foot -e ollama run gemma4-e4b-local",
                        "cooldown_minutes": 0,
                    },
                },
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(orchestrate, "ROOT", tmp_path)
    monkeypatch.setattr(orchestrate, "STATE_DIR", state_dir)
    monkeypatch.setattr(orchestrate, "STATE_FILE", state_file)
    monkeypatch.setattr(orchestrate, "HANDOFF_FILE", handoff_file)
    monkeypatch.setattr(orchestrate, "LOCAL_CONFIG", local_cfg)
    monkeypatch.setattr(orchestrate, "DEFAULT_CONFIG", default_cfg)

    clock = {"now": 1_700_000_000.0}
    monkeypatch.setattr(orchestrate.time, "time", lambda: clock["now"])

    launched: list[list[str]] = []
    monkeypatch.setattr(orchestrate.shutil, "which", lambda binary: f"/usr/bin/{binary}")
    monkeypatch.setattr(
        orchestrate.subprocess,
        "run",
        lambda args, cwd=None, check=False: launched.append(list(args)),
    )
    monkeypatch.setattr(
        orchestrate.subprocess,
        "getoutput",
        lambda cmd: " M backend/function_app.py"
        if "status" in cmd
        else "abc1234 feat: add orchestrator",
    )

    return {
        "clock": clock,
        "launched": launched,
        "state_file": state_file,
        "handoff_file": handoff_file,
        "local_cfg": local_cfg,
    }


def test_primary_to_local_failover_and_handoff_generation(isolated_orchestrator: dict) -> None:
    cfg = orchestrate.load_config()
    state = orchestrate.load_state(cfg)
    assert state["active"] == "antigravity"

    orchestrate.cmd_rotate("window_exhausted", cfg, state)

    assert state["active"] == "local"
    assert state["cooldowns"]["antigravity"] == pytest.approx(1_700_000_000.0 + 180 * 60)

    handoff_text = isolated_orchestrator["handoff_file"].read_text(encoding="utf-8")
    assert "Incoming Orchestrator:** `local`" in handoff_text
    assert "Rotation Reason:** window_exhausted" in handoff_text
    assert "M backend/function_app.py" in handoff_text
    assert "abc1234 feat: add orchestrator" in handoff_text
    assert "AGENTS.md" in handoff_text


def test_launch_stays_on_local_while_primary_cooldown_active(isolated_orchestrator: dict) -> None:
    cfg = orchestrate.load_config()
    state = orchestrate.load_state(cfg)
    orchestrate.cmd_rotate("quota_exhausted", cfg, state)

    # Advance 60 minutes (120 minutes still remaining on primary cooldown)
    isolated_orchestrator["clock"]["now"] += 60 * 60
    orchestrate.cmd_launch(None, cfg, state)

    assert state["active"] == "local"
    assert isolated_orchestrator["launched"] == [["foot", "-e", "ollama", "run", "gemma4-e4b-local"]]


def test_cooldown_window_expiry_auto_recovers_to_primary(isolated_orchestrator: dict) -> None:
    cfg = orchestrate.load_config()
    state = orchestrate.load_state(cfg)
    orchestrate.cmd_rotate("quota_exhausted", cfg, state)

    # Advance past the 180-minute cooldown window
    isolated_orchestrator["clock"]["now"] += 180 * 60 + 1
    orchestrate.cmd_launch(None, cfg, state)

    assert state["active"] == "antigravity"
    assert "antigravity" not in state["cooldowns"]

    persisted = json.loads(isolated_orchestrator["state_file"].read_text(encoding="utf-8"))
    assert persisted["active"] == "antigravity"
    assert isolated_orchestrator["launched"] == [["agy"]]


def test_default_config_supports_claude_and_codex_selection(isolated_orchestrator: dict) -> None:
    isolated_orchestrator["local_cfg"].unlink()
    cfg = orchestrate.load_config()
    state = orchestrate.load_state(cfg)

    orchestrate.cmd_use("claude", cfg, state)
    orchestrate.cmd_launch(None, cfg, state)

    assert state["active"] == "claude"
    assert isolated_orchestrator["launched"] == [["claude"]]
