"""Antigravity (agy) token usage, quota limits, and active session collector.

Reads token usage directly and incrementally from Antigravity's native conversation
transcripts (~/.gemini/antigravity-cli/brain/*/.system_generated/logs/transcript.jsonl),
and enriches live session metadata (context window size, plan tier, workspace, state)
from the optional statusLine hook (~/.local/share/dev-dashboard/agy_telemetry.json).
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from dev_dashboard.config import HISTORY_PATH, TELEMETRY_PATH

MAX_TRANSCRIPT_AGE_SECONDS = 8 * 24 * 3600


def _parse_iso_ts(raw: Any, fallback: float) -> float:
    if isinstance(raw, (int, float)):
        return float(raw)
    if not isinstance(raw, str) or not raw:
        return fallback
    try:
        s = raw.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return datetime.fromisoformat(s).timestamp()
    except ValueError:
        return fallback


def _infer_context_window(model_name: str, default_ctx: int) -> int:
    low = (model_name or "").lower()
    if "claude" in low:
        return 200_000
    if "gpt-4" in low or "o3" in low or "o4" in low:
        return 200_000
    if "gemini" in low:
        return max(1_000_000, default_ctx)
    return max(200_000, default_ctx)


@dataclass
class _TranscriptCacheEntry:
    conv_id: str
    path: Path
    mtime_ns: int = 0
    mtime: float = 0.0
    size: int = 0
    offset: int = 0
    # Tuples of (ts, model, input_tokens, cache_read_tokens, output_tokens)
    turns: list[tuple[float, str, int, int, int]] = field(default_factory=list)
    latest_ts: float = 0.0
    latest_model: str = ""
    latest_context_tokens: int = 0
    total_input: int = 0
    total_cache: int = 0
    total_output: int = 0


class AntigravityCollector:
    """Aggregates real Antigravity transcript token metrics + optional statusLine telemetry."""

    def __init__(
        self,
        antigravity_dir: str,
        token_limits: dict[str, Any],
        telemetry_path: Path = TELEMETRY_PATH,
        history_path: Path = HISTORY_PATH,
    ) -> None:
        self._agy_dir = Path(antigravity_dir)
        self._limits = token_limits
        self._telemetry_path = telemetry_path
        self._history_path = history_path
        self._hook_check_ts: float = 0.0
        self._hook_installed: bool = False
        self._transcript_cache: dict[str, _TranscriptCacheEntry] = {}
        self._last_scan_mono: float = 0.0
        self._brain_count: int = 0
        self._recent_convs: list[dict[str, Any]] = []

    def update_limits(self, token_limits: dict[str, Any]) -> None:
        self._limits = token_limits

    def _check_hook_installed(self, now: float) -> bool:
        if now - self._hook_check_ts < 15.0:
            return self._hook_installed
        self._hook_check_ts = now
        settings_path = self._agy_dir / "settings.json"
        if not settings_path.is_file():
            self._hook_installed = False
            return False
        try:
            data = json.loads(settings_path.read_text(encoding="utf-8"))
            sl = data.get("statusLine", {})
            cmd = str(sl.get("command", ""))
            enabled = sl.get("enabled", True)
            self._hook_installed = bool(enabled and "agy_hook.py" in cmd)
        except (OSError, json.JSONDecodeError, AttributeError):
            self._hook_installed = False
        return self._hook_installed

    def _refresh_transcripts(self, now_mono: float, now_wall: float) -> None:
        """Incrementally read only newly appended bytes of recently active transcript.jsonl files."""
        if self._last_scan_mono > 0 and (now_mono - self._last_scan_mono) < 1.0:
            return
        self._last_scan_mono = now_mono

        brain_dir = self._agy_dir / "brain"
        if not brain_dir.is_dir():
            self._brain_count = 0
            self._recent_convs = []
            return

        cutoff_mtime = now_wall - MAX_TRANSCRIPT_AGE_SECONDS
        seen_ids: set[str] = set()
        convs_summary: list[dict[str, Any]] = []

        try:
            entries = list(brain_dir.iterdir())
        except OSError:
            return

        for entry in entries:
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            conv_id = entry.name
            seen_ids.add(conv_id)
            transcript = entry / ".system_generated" / "logs" / "transcript.jsonl"

            try:
                if transcript.is_file():
                    st = transcript.stat()
                    has_file = True
                else:
                    st = entry.stat()
                    has_file = False
            except OSError:
                continue

            convs_summary.append(
                {
                    "id": conv_id,
                    "short_id": conv_id[:8],
                    "mtime": st.st_mtime,
                    "size_kb": round(st.st_size / 1024.0, 1) if has_file else 0.0,
                }
            )

            if not has_file or st.st_mtime < cutoff_mtime:
                self._transcript_cache.pop(conv_id, None)
                continue

            cached = self._transcript_cache.get(conv_id)
            if (
                cached is not None
                and cached.mtime_ns == st.st_mtime_ns
                and cached.size == st.st_size
            ):
                continue

            if cached is None or st.st_size < cached.offset:
                cached = _TranscriptCacheEntry(conv_id=conv_id, path=transcript)
                self._transcript_cache[conv_id] = cached

            try:
                with transcript.open("rb") as fh:
                    fh.seek(cached.offset)
                    chunk = fh.read()
                    # Only advance offset up to the last complete newline so partial writes
                    # are cleanly picked up on the next tick.
                    last_nl = chunk.rfind(b"\n")
                    if last_nl == -1:
                        continue
                    complete = chunk[: last_nl + 1]
                    cached.offset += len(complete)
            except OSError:
                continue

            for raw_line in complete.splitlines():
                if not raw_line or b"tokens" not in raw_line:
                    continue
                try:
                    rec = json.loads(raw_line.decode("utf-8", errors="replace"))
                except json.JSONDecodeError:
                    continue
                if not isinstance(rec, dict):
                    continue
                t_in = int(rec.get("input_tokens") or 0)
                t_cache = int(rec.get("cache_read_tokens") or 0)
                t_out = int(rec.get("output_tokens") or 0)
                if t_in <= 0 and t_cache <= 0 and t_out <= 0:
                    continue

                ts = _parse_iso_ts(rec.get("created_at"), st.st_mtime)
                model = str(rec.get("model") or "unknown")
                cached.turns.append((ts, model, t_in, t_cache, t_out))
                cached.total_input += t_in
                cached.total_cache += t_cache
                cached.total_output += t_out
                if ts >= cached.latest_ts:
                    cached.latest_ts = ts
                    cached.latest_model = model
                    cached.latest_context_tokens = t_in + t_cache + t_out

            cached.mtime_ns = st.st_mtime_ns
            cached.mtime = st.st_mtime
            cached.size = st.st_size

        # Drop conversations that were deleted
        for stale_id in list(self._transcript_cache.keys()):
            if stale_id not in seen_ids:
                self._transcript_cache.pop(stale_id, None)

        convs_summary.sort(key=lambda c: c["mtime"], reverse=True)
        self._brain_count = len(convs_summary)
        self._recent_convs = convs_summary[:5]

    def _read_live_telemetry(self) -> dict[str, Any]:
        if not self._telemetry_path.is_file():
            return {}
        try:
            data = json.loads(self._telemetry_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _aggregate_usage(self, now_wall: float) -> tuple[dict[str, Any], str]:
        """Aggregate 5h, Today, and 7d token usage from transcripts (primary) or hook history (fallback)."""
        cutoff_5h = now_wall - 5 * 3600
        cutoff_7d = now_wall - 7 * 24 * 3600
        start_of_day = datetime.fromtimestamp(now_wall).replace(
            hour=0, minute=0, second=0, microsecond=0
        ).timestamp()

        w5 = [0, 0, 0]  # [input, cache, output]
        day = [0, 0, 0]
        w7 = [0, 0, 0]
        oldest_5h_ts: float | None = None
        by_model_7d: dict[str, int] = {}
        transcript_turns_found = 0

        for entry in self._transcript_cache.values():
            for ts, model, t_in, t_cache, t_out in entry.turns:
                if ts < cutoff_7d:
                    continue
                transcript_turns_found += 1
                tot = t_in + t_cache + t_out
                w7[0] += t_in
                w7[1] += t_cache
                w7[2] += t_out
                by_model_7d[model] = by_model_7d.get(model, 0) + tot
                if ts >= start_of_day:
                    day[0] += t_in
                    day[1] += t_cache
                    day[2] += t_out
                if ts >= cutoff_5h:
                    w5[0] += t_in
                    w5[1] += t_cache
                    w5[2] += t_out
                    if oldest_5h_ts is None or ts < oldest_5h_ts:
                        oldest_5h_ts = ts

        source = "transcripts"

        if transcript_turns_found == 0 and self._history_path.is_file():
            source = "hook"
            try:
                with self._history_path.open("r", encoding="utf-8") as fh:
                    for line in fh:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            rec = json.loads(line)
                            ts = float(rec.get("ts", 0))
                            if ts < cutoff_7d:
                                continue
                            d_in = int(rec.get("delta_in", 0))
                            d_out = int(rec.get("delta_out", 0))
                            model = str(rec.get("model", "unknown"))
                            w7[0] += d_in
                            w7[2] += d_out
                            by_model_7d[model] = by_model_7d.get(model, 0) + d_in + d_out
                            if ts >= start_of_day:
                                day[0] += d_in
                                day[2] += d_out
                            if ts >= cutoff_5h:
                                w5[0] += d_in
                                w5[2] += d_out
                        except (ValueError, TypeError):
                            continue
            except OSError:
                pass
        elif transcript_turns_found == 0:
            source = "none"

        lim_5h = max(1, int(self._limits.get("rolling_5h_tokens", 2_000_000)))
        lim_day = max(1, int(self._limits.get("daily_tokens", 6_000_000)))
        lim_7d = max(1, int(self._limits.get("weekly_tokens", 25_000_000)))
        count_cache = bool(self._limits.get("count_cache_in_limit", False))

        def _bucket(vals: list[int], limit: int) -> dict[str, Any]:
            effective = vals[0] + vals[2]  # New input + output (excludes prompt cache hits)
            raw_total = vals[0] + vals[1] + vals[2]
            counted = raw_total if count_cache else effective
            return {
                "input_tokens": vals[0],
                "cache_read_tokens": vals[1],
                "output_tokens": vals[2],
                "effective_tokens": effective,
                "raw_total_tokens": raw_total,
                "total_tokens": counted,
                "limit_tokens": limit,
                "used_pct": round(min(100.0, (counted / limit) * 100.0), 1),
                "remaining_tokens": max(0, limit - counted),
            }

        w5_bucket = _bucket(w5, lim_5h)
        if oldest_5h_ts is not None:
            release_ts = oldest_5h_ts + 5 * 3600
            w5_bucket["next_release_s"] = max(0, int(release_ts - now_wall))
            w5_bucket["next_release_at"] = datetime.fromtimestamp(release_ts).strftime("%H:%M")
        else:
            w5_bucket["next_release_s"] = None
            w5_bucket["next_release_at"] = None

        usage = {
            "window_5h": w5_bucket,
            "today": _bucket(day, lim_day),
            "window_7d": _bucket(w7, lim_7d),
            "by_model_7d": sorted(by_model_7d.items(), key=lambda kv: kv[1], reverse=True)[:4],
        }
        return usage, source

    def _build_active_session(self, live: dict[str, Any]) -> dict[str, Any] | None:
        hook_session: dict[str, Any] | None = None
        sessions = live.get("sessions", {}) if isinstance(live.get("sessions"), dict) else {}
        active_id = live.get("active_session_id")
        if active_id and active_id in sessions:
            hook_session = dict(sessions[active_id])
        elif sessions:
            hook_session = dict(
                max(sessions.values(), key=lambda s: float(s.get("updated_at", 0)))
            )

        # Find the most recently active transcript entry
        latest_tr: _TranscriptCacheEntry | None = None
        for entry in self._transcript_cache.values():
            if entry.turns and (latest_tr is None or entry.latest_ts > latest_tr.latest_ts):
                latest_tr = entry

        if latest_tr is None and hook_session is None:
            return None

        default_ctx = int(self._limits.get("default_context_window", 1_000_000))

        if latest_tr is not None:
            model = latest_tr.latest_model or "unknown"
            ctx_tokens = latest_tr.latest_context_tokens
            ctx_size = _infer_context_window(model, default_ctx)
            used_pct = min(100.0, (ctx_tokens / ctx_size) * 100.0) if ctx_size > 0 else 0.0
            workspace = ""
            effort = ""
            plan_tier = ""
            updated_at = latest_tr.latest_ts

            # Enrich with hook metadata when available and matching/fresh
            if hook_session:
                if hook_session.get("workspace"):
                    workspace = str(hook_session["workspace"])
                if hook_session.get("effort"):
                    effort = str(hook_session["effort"])
                if hook_session.get("plan_tier"):
                    plan_tier = str(hook_session["plan_tier"])
                hook_ctx_size = int(hook_session.get("context_window_size") or 0)
                if hook_ctx_size > 0:
                    ctx_size = hook_ctx_size
                    used_pct = min(100.0, (ctx_tokens / ctx_size) * 100.0)
                if float(hook_session.get("updated_at") or 0) > updated_at:
                    updated_at = float(hook_session["updated_at"])
                    if hook_session.get("used_percentage"):
                        used_pct = float(hook_session["used_percentage"])

            return {
                "session_id": latest_tr.conv_id,
                "model": model,
                "effort": effort,
                "workspace": workspace,
                "plan_tier": plan_tier,
                "context_window_size": ctx_size,
                "context_tokens": ctx_tokens,
                "total_input_tokens": latest_tr.total_input,
                "total_cache_tokens": latest_tr.total_cache,
                "total_output_tokens": latest_tr.total_output,
                "turns": len(latest_tr.turns),
                "used_percentage": round(used_pct, 1),
                "remaining_percentage": round(max(0.0, 100.0 - used_pct), 1),
                "exceeds_200k_tokens": ctx_tokens > 200_000,
                "updated_at": updated_at,
            }

        # Hook-only fallback
        assert hook_session is not None
        ctx_tokens = int(hook_session.get("total_input_tokens", 0)) + int(
            hook_session.get("total_output_tokens", 0)
        )
        hook_session.setdefault("context_tokens", ctx_tokens)
        hook_session.setdefault("total_cache_tokens", 0)
        return hook_session

    def collect(self, agy_processes: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        now_mono = time.monotonic()
        now_wall = time.time()
        agy_procs = agy_processes or []

        hook_installed = self._check_hook_installed(now_mono)
        self._refresh_transcripts(now_mono, now_wall)
        live = self._read_live_telemetry()
        usage, data_source = self._aggregate_usage(now_wall)
        active_session = self._build_active_session(live)

        last_update_age: int | None = None
        if active_session and active_session.get("updated_at"):
            last_update_age = max(0, int(now_wall - float(active_session["updated_at"])))

        if agy_procs:
            state = "RUNNING"
        elif last_update_age is not None and last_update_age < 60:
            state = "ACTIVE"
        else:
            state = "IDLE"

        if data_source == "transcripts" and hook_installed:
            source_label = "Logs+Hook"
        elif data_source == "transcripts":
            source_label = "Logs"
        elif data_source == "hook":
            source_label = "Hook"
        else:
            source_label = "Aguard."

        return {
            "state": state,
            "hook_installed": hook_installed,
            "data_source": data_source,
            "source_label": source_label,
            "running_processes": len(agy_procs),
            "active_session": active_session,
            "last_update_age_s": last_update_age,
            "usage": usage,
            "brain_conversations_count": self._brain_count,
            "recent_conversations": self._recent_convs,
            "thresholds": {
                "context_warn_pct": self._limits.get("context_warn_pct", 75),
                "quota_warn_pct": self._limits.get("quota_warn_pct", 80),
            },
        }
