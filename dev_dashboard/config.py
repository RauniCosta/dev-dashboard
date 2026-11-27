"""Configuration management for Dev Dashboard."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "dev-dashboard"
DATA_DIR = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "dev-dashboard"
CONFIG_PATH = CONFIG_DIR / "config.json"
TELEMETRY_PATH = DATA_DIR / "agy_telemetry.json"
HISTORY_PATH = DATA_DIR / "agy_history.jsonl"

DEFAULT_CONFIG: dict[str, Any] = {
    "refresh_seconds": 1.5,
    "projects_dir": str(Path.home() / "dev" / "projects"),
    "antigravity_dir": str(Path.home() / ".gemini" / "antigravity-cli"),
    "token_limits": {
        "rolling_5h_tokens": 2_000_000,
        "daily_tokens": 6_000_000,
        "weekly_tokens": 25_000_000,
        "count_cache_in_limit": False,
        "default_context_window": 1_000_000,
        "context_warn_pct": 75,
        "quota_warn_pct": 80,
    },
    "web": {
        "host": "0.0.0.0",
        "port": 8787,
    },
    "ascii_only": False,
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(result.get(k), dict):
            result[k] = _deep_merge(result[k], v)
        else:
            result[k] = v
    return result


def load_config(path: Path = CONFIG_PATH) -> dict[str, Any]:
    if not path.exists():
        return json.loads(json.dumps(DEFAULT_CONFIG))
    try:
        with path.open("r", encoding="utf-8") as fh:
            user_cfg = json.load(fh)
        if isinstance(user_cfg, dict):
            return _deep_merge(DEFAULT_CONFIG, user_cfg)
    except (OSError, json.JSONDecodeError):
        pass
    return json.loads(json.dumps(DEFAULT_CONFIG))


def save_config(cfg: dict[str, Any], path: Path = CONFIG_PATH) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        tmp.replace(path)
        return True
    except OSError:
        return False
