#!/usr/bin/env python3
"""Optional multi-orchestrator selector and quota-rotation helper for RouteMaster."""

from __future__ import annotations

import argparse
import json
import shlex
import shutil
import subprocess
import re
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = ROOT / ".routemaster"
STATE_FILE = STATE_DIR / "state.json"
HANDOFF_FILE = STATE_DIR / "HANDOFF.md"
LOCAL_CONFIG = STATE_DIR / "orchestrator.local.json"
DEFAULT_CONFIG = ROOT / "orchestrator.example.json"


def load_config() -> dict:
    cfg_path = LOCAL_CONFIG if LOCAL_CONFIG.exists() else DEFAULT_CONFIG
    return json.loads(cfg_path.read_text(encoding="utf-8"))


def load_state(cfg: dict) -> dict:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {"active": cfg.get("default_primary", "antigravity"), "cooldowns": {}}


def save_state(state: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def write_handoff(reason: str, next_agent: str) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    git_status = subprocess.getoutput("git status -s") or "(clean working tree)"
    recent_commits = subprocess.getoutput("git log -n 3 --oneline") or "(no commits)"
    content = (
        f"# RouteMaster Orchestrator Handoff\n\n"
        f"- **Timestamp:** {time.strftime('%Y-%m-%d %H:%M:%S %Z')}\n"
        f"- **Incoming Orchestrator:** `{next_agent}`\n"
        f"- **Rotation Reason:** {reason}\n\n"
        f"## Working Tree Status\n```text\n{git_status}\n```\n\n"
        f"## Recent Commits\n```text\n{recent_commits}\n```\n\n"
        f"## Resume Instructions\n"
        f"Read `AGENTS.md` to enforce repository invariants, verify `.venv/bin/pytest -v`, and continue the active task.\n"
    )
    HANDOFF_FILE.write_text(content, encoding="utf-8")


def cmd_list(cfg: dict, state: dict) -> None:
    now = time.time()
    active = state.get("active")
    cooldowns = state.get("cooldowns", {})
    for name in cfg["rotation_order"]:
        spec = cfg["agents"][name]
        cmd_bin = shlex.split(spec["command"])[0]
        installed = "installed" if shutil.which(cmd_bin) else "not found"
        until = float(cooldowns.get(name, 0))
        status = f"cooling ({int((until - now) // 60)}m left)" if until > now else "ready"
        marker = "*" if name == active else " "
        print(f"{marker} {name:<12} | {status:<18} | {installed:<11} | cmd: {spec['command']}")


def cmd_use(agent: str, cfg: dict, state: dict) -> None:
    if agent not in cfg["agents"]:
        raise SystemExit(f"Unknown agent '{agent}'. Available: {', '.join(cfg['agents'])}")
    state["active"] = agent
    cooldowns = state.setdefault("cooldowns", {})
    cooldowns.pop(agent, None)
    cooldowns.pop(cfg.get("default_primary", ""), None)
    save_state(state)
    print(f"Active orchestrator set to: {agent}")


def _parse_until(until_str: str) -> float:
    match = re.search(r"(\d{1,2}/\d{1,2}/\d{4},\s*\d{1,2}:\d{2}:\d{2}\s*[AP]M)", until_str)
    raw = match.group(1) if match else until_str.strip()
    normalized = re.sub(r"\s+", " ", raw)
    return datetime.strptime(normalized, "%m/%d/%Y, %I:%M:%S %p").timestamp()


def cmd_rotate(reason: str, cfg: dict, state: dict, until: str | None = None) -> None:
    now = time.time()
    order = cfg["rotation_order"]
    current = state.get("active", order[0])
    if until:
        target_ts = _parse_until(until)
        if target_ts > now:
            state.setdefault("cooldowns", {})[current] = target_ts
    else:
        cooldown_mins = cfg["agents"].get(current, {}).get("cooldown_minutes", 0)
        if cooldown_mins > 0:
            state.setdefault("cooldowns", {})[current] = now + (cooldown_mins * 60)

    next_agent = "local"
    start_idx = (order.index(current) + 1) if current in order else 0
    for offset in range(len(order)):
        candidate = order[(start_idx + offset) % len(order)]
        if float(state.get("cooldowns", {}).get(candidate, 0)) <= now:
            next_agent = candidate
            break

    state["active"] = next_agent
    save_state(state)
    write_handoff(reason, next_agent)
    print(f"Rotated: {current} -> {next_agent} (reason: {reason})")
    print(f"Handoff packet saved to: {HANDOFF_FILE.relative_to(ROOT)}")


def cmd_launch(agent_override: str | None, cfg: dict, state: dict) -> None:
    now = time.time()
    cooldowns = state.setdefault("cooldowns", {})
    primary = cfg.get("default_primary", cfg["rotation_order"][0])
    if (
        not agent_override
        and state.get("active") != primary
        and primary in cooldowns
        and float(cooldowns[primary]) <= now
    ):
        state["active"] = primary
        cooldowns.pop(primary, None)
        save_state(state)

    target = agent_override or state.get("active", primary)
    if target not in cfg["agents"]:
        raise SystemExit(f"Unknown agent '{target}'.")
    cmd_str = cfg["agents"][target]["command"]
    args = shlex.split(cmd_str)
    if shutil.which(args[0]) is None:
        raise SystemExit(f"Executable '{args[0]}' not found on PATH for agent '{target}'.")
    print(f"Launching [{target}]: {cmd_str}")
    if HANDOFF_FILE.exists():
        print(f"Context ready in {HANDOFF_FILE.relative_to(ROOT)} (pair with AGENTS.md).")
    subprocess.run(args, cwd=ROOT, check=False)


def main() -> None:
    parser = argparse.ArgumentParser(description="Optional RouteMaster orchestrator selector & rotator")
    sub = parser.add_subparsers(dest="subcmd", required=True)

    sub.add_parser("list", help="Show configured orchestrators and cooldown states")

    p_use = sub.add_parser("use", help="Select active orchestrator")
    p_use.add_argument("agent")

    p_rot = sub.add_parser("rotate", help="Put current agent in cooldown, write HANDOFF.md, and switch")
    p_rot.add_argument("--reason", default="quota_threshold_reached")
    p_rot.add_argument("--until", default=None, help="Reset timestamp or pasted quota message")

    p_run = sub.add_parser("launch", help="Launch the active or specified orchestrator")
    p_run.add_argument("--agent", default=None)

    args = parser.parse_args()
    cfg = load_config()
    state = load_state(cfg)

    if args.subcmd == "list":
        cmd_list(cfg, state)
    elif args.subcmd == "use":
        cmd_use(args.agent, cfg, state)
    elif args.subcmd == "rotate":
        cmd_rotate(args.reason, cfg, state, until=args.until)
    elif args.subcmd == "launch":
        cmd_launch(args.agent, cfg, state)


if __name__ == "__main__":
    main()
