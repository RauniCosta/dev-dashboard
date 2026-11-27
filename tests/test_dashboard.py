"""Automated tests for Dev Dashboard collectors, Antigravity telemetry hook, CLI, and TUI."""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dev_dashboard.agy_hook import format_tokens, ingest_payload  # noqa: E402
from dev_dashboard.antigravity import AntigravityCollector  # noqa: E402
from dev_dashboard.cli import collect_snapshot  # noqa: E402
from dev_dashboard.config import DEFAULT_CONFIG, load_config, save_config  # noqa: E402
from dev_dashboard.hardware import HardwareCollector  # noqa: E402
from dev_dashboard.runtime import RuntimeCollector  # noqa: E402
from dev_dashboard.tui import DashboardTUI  # noqa: E402


class FakeWindow:
    """Minimal curses window double for layout/bounds testing."""

    def __init__(self, h: int, w: int) -> None:
        self.h = h
        self.w = w
        self.calls: list[tuple[int, int, str]] = []

    def getmaxyx(self) -> tuple[int, int]:
        return (self.h, self.w)

    def erase(self) -> None:
        self.calls.clear()

    def addnstr(self, y: int, x: int, text: str, n: int, attr: int = 0) -> None:
        assert 0 <= y < self.h, f"y out of bounds: {y} (h={self.h})"
        assert 0 <= x < self.w, f"x out of bounds: {x} (w={self.w})"
        if y == self.h - 1:
            assert x + min(len(text), n) < self.w, "attempted bottom-right write"
        self.calls.append((y, x, text[:n]))

    def refresh(self) -> None:
        pass


class TestDevDashboard(unittest.TestCase):
    def test_hardware_collector(self) -> None:
        hw = HardwareCollector()
        time.sleep(0.05)
        data = hw.collect()
        self.assertGreaterEqual(data["cpu"]["core_count"], 1)
        self.assertGreater(data["memory"]["total_mb"], 0)
        self.assertIsInstance(data["disks"], list)
        self.assertIsInstance(data["network"], list)
        self.assertGreaterEqual(data["uptime_seconds"], 0)

    def test_runtime_collector(self) -> None:
        rt = RuntimeCollector(str(ROOT.parent))
        rt.collect()
        time.sleep(0.05)
        data = rt.collect(sort_by="mem", dev_only=False)
        self.assertGreater(data["total_processes"], 0)
        self.assertIsInstance(data["top_processes"], list)
        self.assertIsInstance(data["projects"], list)

    def test_agy_hook_deduplication_and_windows(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            tel_p = td_p / "telemetry.json"
            hist_p = td_p / "history.jsonl"
            now = time.time()

            # Turn 1: 10k input, 2k output
            ingest_payload(
                {
                    "session_id": "sess-1",
                    "model": {"display_name": "Gemini Pro", "effort": "high"},
                    "workspace": {"current_dir": "/home/rauni/dev/projects/dev-dashboard"},
                    "context_window": {
                        "context_window_size": 200_000,
                        "total_input_tokens": 10_000,
                        "total_output_tokens": 2_000,
                        "used_percentage": 6.0,
                    },
                },
                telemetry_path=tel_p,
                history_path=hist_p,
                now_ts=now - 120,
            )

            # Duplicate statusLine redraw with identical counts -> must NOT double count
            ingest_payload(
                {
                    "session_id": "sess-1",
                    "model": {"display_name": "Gemini Pro", "effort": "high"},
                    "context_window": {
                        "context_window_size": 200_000,
                        "total_input_tokens": 10_000,
                        "total_output_tokens": 2_000,
                        "used_percentage": 6.0,
                    },
                },
                telemetry_path=tel_p,
                history_path=hist_p,
                now_ts=now - 60,
            )

            # Turn 2: cumulative climbs to 25k input, 5k output (+15k in, +3k out)
            ingest_payload(
                {
                    "session_id": "sess-1",
                    "model": {"display_name": "Gemini Pro", "effort": "high"},
                    "context_window": {
                        "context_window_size": 200_000,
                        "total_input_tokens": 25_000,
                        "total_output_tokens": 5_000,
                        "used_percentage": 15.0,
                    },
                },
                telemetry_path=tel_p,
                history_path=hist_p,
                now_ts=now - 10,
            )

            # Older session 2 days ago (outside 5h, inside 7d)
            ingest_payload(
                {
                    "session_id": "sess-old",
                    "model": "Gemini Flash",
                    "context_window": {
                        "context_window_size": 100_000,
                        "total_input_tokens": 40_000,
                        "total_output_tokens": 10_000,
                    },
                },
                telemetry_path=tel_p,
                history_path=hist_p,
                now_ts=now - 2 * 86400,
            )

            collector = AntigravityCollector(
                antigravity_dir=str(td_p),
                token_limits={"rolling_5h_tokens": 100_000, "daily_tokens": 200_000, "weekly_tokens": 500_000},
                telemetry_path=tel_p,
                history_path=hist_p,
            )
            data = collector.collect(agy_processes=[{"pid": 1}])
            self.assertEqual(data["state"], "RUNNING")
            self.assertEqual(data["usage"]["window_5h"]["total_tokens"], 30_000)
            self.assertEqual(data["usage"]["window_5h"]["used_pct"], 30.0)
            self.assertEqual(data["usage"]["window_7d"]["total_tokens"], 80_000)
            self.assertEqual(data["usage"]["window_7d"]["used_pct"], 16.0)

    def test_config_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config.json"
            cfg = load_config(p)
            cfg["token_limits"]["rolling_5h_tokens"] = 3_500_000
            self.assertTrue(save_config(cfg, p))
            reloaded = load_config(p)
            self.assertEqual(reloaded["token_limits"]["rolling_5h_tokens"], 3_500_000)
            self.assertEqual(reloaded["web"]["port"], DEFAULT_CONFIG["web"]["port"])

    def test_tui_renders_80x24_and_120x35_without_bounds_errors(self) -> None:
        cfg = load_config(Path("/nonexistent/dev-dashboard-config.json"))
        snap = collect_snapshot(cfg, wait_sample=0.05)
        tui = DashboardTUI(cfg)

        # Monkey-patch curses.has_colors to False so we can render outside curses.initscr()
        import dev_dashboard.tui as tui_mod

        orig_has_colors = tui_mod.curses.has_colors
        orig_color_pair = tui_mod.curses.color_pair
        tui_mod.curses.has_colors = lambda: False
        tui_mod.curses.color_pair = lambda _n: 0
        try:
            for dims in ((24, 80), (35, 120), (12, 44)):
                win = FakeWindow(*dims)
                tui.render_once(win, snap["hardware"], snap["antigravity"], snap["runtime"])
                self.assertGreater(len(win.calls), 10)
        finally:
            tui_mod.curses.has_colors = orig_has_colors
            tui_mod.curses.color_pair = orig_color_pair

    def test_transcript_incremental_parsing_and_live_updates(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            agy_dir = Path(td)
            logs_dir = agy_dir / "brain" / "conv-12345678" / ".system_generated" / "logs"
            logs_dir.mkdir(parents=True)
            tr = logs_dir / "transcript.jsonl"

            from datetime import datetime, timezone

            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            tr.write_text(
                json.dumps(
                    {
                        "step_index": 1,
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "created_at": now_iso,
                        "model": "gemini-4-neon-high",
                        "input_tokens": 5_000,
                        "cache_read_tokens": 20_000,
                        "output_tokens": 1_000,
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            collector = AntigravityCollector(
                antigravity_dir=str(agy_dir),
                token_limits={"rolling_5h_tokens": 100_000, "daily_tokens": 200_000, "weekly_tokens": 500_000},
                telemetry_path=agy_dir / "no_tel.json",
                history_path=agy_dir / "no_hist.jsonl",
            )
            first = collector.collect(agy_processes=[{"pid": 1}])
            self.assertEqual(first["data_source"], "transcripts")
            # Default budget counts effective tokens (In + Out), keeping Cache separate
            self.assertEqual(first["usage"]["window_5h"]["total_tokens"], 6_000)
            self.assertEqual(first["usage"]["window_5h"]["raw_total_tokens"], 26_000)
            self.assertEqual(first["usage"]["window_5h"]["cache_read_tokens"], 20_000)
            self.assertEqual(first["active_session"]["context_tokens"], 26_000)
            self.assertEqual(first["active_session"]["model"], "gemini-4-neon-high")

            # Append a new turn live and force a rescan
            with tr.open("a", encoding="utf-8") as fh:
                fh.write(
                    json.dumps(
                        {
                            "step_index": 2,
                            "source": "MODEL",
                            "type": "PLANNER_RESPONSE",
                            "created_at": now_iso,
                            "model": "gemini-4-neon-high",
                            "input_tokens": 2_000,
                            "cache_read_tokens": 30_000,
                            "output_tokens": 2_000,
                        }
                    )
                    + "\n"
                )
            collector._last_scan_mono = 0.0
            second = collector.collect(agy_processes=[{"pid": 1}])
            self.assertEqual(second["usage"]["window_5h"]["total_tokens"], 10_000)
            self.assertEqual(second["usage"]["window_5h"]["raw_total_tokens"], 60_000)
            self.assertEqual(second["active_session"]["context_tokens"], 34_000)
            self.assertEqual(second["active_session"]["turns"], 2)

    def test_agy_hook_percentage_only_payload(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            tel_p = td_p / "telemetry.json"
            hist_p = td_p / "history.jsonl"
            entry = ingest_payload(
                {
                    "session_id": "sess-pct",
                    "model": {"id": "Gemini 3.7 Flash", "display_name": "Gemini 3.7 Flash"},
                    "plan_tier": "Gemini Pro",
                    "context_window": {
                        "used_percentage": 10.0,
                        "context_window_size": 1_000_000,
                    },
                },
                telemetry_path=tel_p,
                history_path=hist_p,
            )
            self.assertEqual(entry["total_input_tokens"], 100_000)
            self.assertEqual(entry["used_percentage"], 10.0)
            self.assertEqual(entry["plan_tier"], "Gemini Pro")

    def test_format_tokens(self) -> None:
        self.assertEqual(format_tokens(500), "500")
        self.assertEqual(format_tokens(12_500), "12.5k")
        self.assertEqual(format_tokens(2_500_000), "2.50M")


if __name__ == "__main__":
    unittest.main()
