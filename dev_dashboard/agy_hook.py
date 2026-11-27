#!/usr/bin/env python3
"""Antigravity CLI statusLine hook: records live token/session telemetry and prints a compact status bar.

Configured in ~/.gemini/antigravity-cli/settings.json under "statusLine":
{
  "statusLine": {
    "type": "command",
    "command": "python3 /path/to/dev-dashboard/dev_dashboard/agy_hook.py",
    "enabled": true,
    "stack_with_default": true
  }
}
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

# Support running directly as a standalone script without PYTHONPATH
_THIS_DIR = Path(__file__).resolve().parent
_ROOT_DIR = _THIS_DIR.parent
if str(_ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(_ROOT_DIR))

from dev_dashboard.config import DATA_DIR, HISTORY_PATH, TELEMETRY_PATH, load_config  # noqa: E402

RETENTION_SECONDS = 14 * 24 * 3600


def format_tokens(n: int | float) -> str:
    val = float(n)
    if val >= 1_000_000:
        return f"{val / 1_000_000:.2f}M"
    if val >= 1_000:
        return f"{val / 1_000:.1f}k"
    return str(int(val))


def _extract_model(payload: dict[str, Any]) -> tuple[str, str]:
    raw_model = payload.get("model")
    if isinstance(raw_model, dict):
        name = str(
            raw_model.get("display_name")
            or raw_model.get("name")
            or raw_model.get("id")
            or "unknown"
        )
        effort = str(raw_model.get("effort") or payload.get("effort") or "")
        return name, effort
    if isinstance(raw_model, str) and raw_model.strip():
        return raw_model.strip(), str(payload.get("effort") or "")
    return "unknown", str(payload.get("effort") or "")


def _extract_workspace(payload: dict[str, Any]) -> str:
    ws = payload.get("workspace")
    if isinstance(ws, dict):
        return str(ws.get("current_dir") or ws.get("project_dir") or ws.get("path") or "")
    if isinstance(ws, str):
        return ws
    return str(payload.get("cwd") or os.getcwd())


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _prune_history(history_path: Path, now_ts: float) -> None:
    try:
        if not history_path.exists() or history_path.stat().st_size < 512_000:
            return
        cutoff = now_ts - RETENTION_SECONDS
        kept: list[str] = []
        with history_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                    if float(rec.get("ts", 0)) >= cutoff:
                        kept.append(line)
                except (ValueError, TypeError):
                    continue
        tmp = history_path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            for line in kept:
                fh.write(line + "\n")
        tmp.replace(history_path)
    except OSError:
        pass


def ingest_payload(
    payload: dict[str, Any],
    telemetry_path: Path = TELEMETRY_PATH,
    history_path: Path = HISTORY_PATH,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Update live telemetry JSON and append deduplicated token deltas to JSONL history."""
    ts = now_ts if now_ts is not None else time.time()
    telemetry_path.parent.mkdir(parents=True, exist_ok=True)

    state: dict[str, Any] = {"sessions": {}}
    if telemetry_path.exists():
        try:
            loaded = json.loads(telemetry_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                state = loaded
                if not isinstance(state.get("sessions"), dict):
                    state["sessions"] = {}
        except (OSError, json.JSONDecodeError):
            state = {"sessions": {}}

    session_id = str(
        payload.get("session_id")
        or payload.get("conversation_id")
        or payload.get("conversationId")
        or "default"
    )
    model_name, effort = _extract_model(payload)
    workspace = _extract_workspace(payload)
    agent_status = str(payload.get("status") or payload.get("state") or "active")

    ctx = payload.get("context_window") if isinstance(payload.get("context_window"), dict) else {}
    ctx_size = _safe_int(ctx.get("context_window_size"), 0)
    total_in = _safe_int(ctx.get("total_input_tokens"), 0)
    total_out = _safe_int(ctx.get("total_output_tokens"), 0)

    current_usage = ctx.get("current_usage") if isinstance(ctx.get("current_usage"), dict) else {}
    if total_in == 0 and current_usage:
        total_in = _safe_int(current_usage.get("input_tokens"), 0)
    if total_out == 0 and current_usage:
        total_out = _safe_int(current_usage.get("output_tokens"), 0)

    used_pct = _safe_float(ctx.get("used_percentage"), -1.0)
    if total_in == 0 and total_out == 0 and used_pct > 0 and ctx_size > 0:
        # Antigravity statusLine often sends used_percentage + context_window_size
        # without total_input_tokens/total_output_tokens.
        total_in = int(round((used_pct / 100.0) * ctx_size))
    if used_pct < 0 and ctx_size > 0:
        used_pct = min(100.0, ((total_in + total_out) / ctx_size) * 100.0)
    elif used_pct < 0:
        used_pct = 0.0

    remaining_pct = _safe_float(ctx.get("remaining_percentage"), max(0.0, 100.0 - used_pct))
    exceeds_200k = bool(ctx.get("exceeds_200k_tokens", (total_in + total_out) > 200_000))
    plan_tier = str(payload.get("plan_tier") or "")

    cost_obj = payload.get("cost") if isinstance(payload.get("cost"), dict) else {}
    cost_usd = _safe_float(
        cost_obj.get("total_cost_usd", cost_obj.get("estimated", 0.0)),
        0.0,
    )

    prev = state["sessions"].get(session_id, {})
    prev_in = _safe_int(prev.get("total_input_tokens"), 0)
    prev_out = _safe_int(prev.get("total_output_tokens"), 0)

    # Calculate positive deltas so repeated statusLine calls never double-count.
    delta_in = total_in - prev_in if total_in >= prev_in else total_in
    delta_out = total_out - prev_out if total_out >= prev_out else total_out

    if delta_in > 0 or delta_out > 0:
        record = {
            "ts": round(ts, 3),
            "session_id": session_id,
            "model": model_name,
            "delta_in": delta_in,
            "delta_out": delta_out,
            "total_delta": delta_in + delta_out,
        }
        try:
            with history_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError:
            pass
        _prune_history(history_path, ts)

    session_entry = {
        "session_id": session_id,
        "model": model_name,
        "effort": effort,
        "workspace": workspace,
        "status": agent_status,
        "context_window_size": ctx_size,
        "total_input_tokens": total_in,
        "total_output_tokens": total_out,
        "used_percentage": round(used_pct, 1),
        "remaining_percentage": round(remaining_pct, 1),
        "exceeds_200k_tokens": exceeds_200k,
        "plan_tier": plan_tier,
        "cost_usd": round(cost_usd, 6),
        "updated_at": round(ts, 3),
    }

    state["sessions"][session_id] = session_entry
    # Keep at most the 30 most recently updated sessions in the live state file
    if len(state["sessions"]) > 30:
        ordered = sorted(
            state["sessions"].items(),
            key=lambda kv: float(kv[1].get("updated_at", 0)),
            reverse=True,
        )
        state["sessions"] = dict(ordered[:30])

    state["active_session_id"] = session_id
    state["updated_at"] = round(ts, 3)

    tmp = telemetry_path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2, ensure_ascii=False)
    tmp.replace(telemetry_path)

    return session_entry


def main() -> int:
    raw = sys.stdin.read().strip()
    if not raw:
        return 0
    try:
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            return 0
    except json.JSONDecodeError:
        return 0

    entry = ingest_payload(payload)

    # Render a clean compact status line for Antigravity CLI
    model = entry["model"]
    used_pct = entry["used_percentage"]
    tot_tok = entry["total_input_tokens"] + entry["total_output_tokens"]
    ctx_max = entry["context_window_size"]
    ctx_str = (
        f"CTX {used_pct:.0f}% ({format_tokens(tot_tok)}/{format_tokens(ctx_max)})"
        if ctx_max > 0
        else f"TOK {format_tokens(tot_tok)}"
    )
    cfg = load_config()
    lim_5h = cfg.get("token_limits", {}).get("rolling_5h_tokens", 2_000_000)
    print(f"Dashboard | {model} | {ctx_str} | Lim5h {format_tokens(lim_5h)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
