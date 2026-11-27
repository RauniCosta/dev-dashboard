"""Command-line interface for Dev Dashboard."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from dev_dashboard import __version__
from dev_dashboard.agy_hook import format_tokens
from dev_dashboard.antigravity import AntigravityCollector
from dev_dashboard.config import load_config
from dev_dashboard.hardware import HardwareCollector
from dev_dashboard.runtime import RuntimeCollector
from dev_dashboard.tui import format_uptime, run_tui
from dev_dashboard.web import run_web_server


def collect_snapshot(cfg: dict[str, Any], wait_sample: float = 0.25) -> dict[str, Any]:
    hw = HardwareCollector()
    rt = RuntimeCollector(cfg["projects_dir"])
    agy = AntigravityCollector(cfg["antigravity_dir"], cfg["token_limits"])
    # Prime process ticks, wait briefly so CPU% deltas are populated
    rt.collect()
    if wait_sample > 0:
        time.sleep(wait_sample)
    hw_data = hw.collect()
    rt_data = rt.collect(sort_by="cpu", dev_only=False)
    agy_data = agy.collect(rt_data.get("agy_processes"))
    return {
        "version": __version__,
        "hardware": hw_data,
        "antigravity": agy_data,
        "runtime": rt_data,
    }


def print_text_snapshot(snap: dict[str, Any]) -> None:
    hw = snap["hardware"]
    agy = snap["antigravity"]
    rt = snap["runtime"]
    cpu = hw["cpu"]
    mem = hw["memory"]
    u = agy["usage"]

    print(f"=== DEV DASHBOARD :: {hw['hostname']} ({hw['primary_ip']}) ===")
    print(f"OS: {hw['os']} | Uptime: {format_uptime(hw['uptime_seconds'])}")
    print(
        f"CPU: {cpu['total_pct']:.1f}% ({cpu['model']}, {cpu['core_count']} cores) "
        f"| Load: {cpu['load_1m']:.2f} {cpu['load_5m']:.2f} {cpu['load_15m']:.2f}"
    )
    print(
        f"RAM: {mem['used_mb']/1024:.2f}/{mem['total_mb']/1024:.2f} GiB ({mem['used_pct']:.1f}%) "
        f"| Swap: {mem['swap_used_mb']/1024:.2f}/{mem['swap_total_mb']/1024:.2f} GiB ({mem['swap_pct']:.1f}%)"
    )
    if hw["disks"]:
        disks_s = " | ".join(
            f"{d['mount']} {d['used_gb']:.1f}/{d['total_gb']:.1f}GB ({d['used_pct']:.0f}%)"
            for d in hw["disks"]
        )
        print(f"Disks: {disks_s}")
    if hw["peak_temp_c"] is not None:
        print(f"Temp: {hw['peak_temp_c']:.1f}C", end="")
        if hw["battery"]["present"]:
            print(f" | Battery: {hw['battery']['capacity_pct']}% ({hw['battery']['status']})")
        else:
            print()

    sess = agy.get("active_session")
    sess_s = ""
    if sess:
        ctx_tok = sess.get("context_tokens", 0)
        sess_s = f" | Modelo: {sess.get('model')} | CTX: {sess.get('used_percentage')}% ({format_tokens(ctx_tok)}/{format_tokens(sess.get('context_window_size', 0))})"
    print(
        f"Antigravity: {agy['state']} | PIDs: {agy['running_processes']} | "
        f"Fonte: {agy.get('source_label', '-')}{sess_s}"
    )
    w5 = u["window_5h"]
    w7 = u["window_7d"]
    rel_s = ""
    if w5.get("next_release_s") is not None:
        rm_h, rm_m = divmod(int(w5["next_release_s"]) // 60, 60)
        rel_s = f" | Libera 5h: {w5['next_release_at']} ({rm_h}h{rm_m:02d}m)"
    print(
        f"  Tokens 5h (In+Out): {format_tokens(w5['total_tokens'])}/{format_tokens(w5['limit_tokens'])} ({w5['used_pct']}%) "
        f"[In:{format_tokens(w5['input_tokens'])} Out:{format_tokens(w5['output_tokens'])} | Cache:{format_tokens(w5.get('cache_read_tokens', 0))}]{rel_s} | "
        f"7d: {format_tokens(w7['total_tokens'])}/{format_tokens(w7['limit_tokens'])} ({w7['used_pct']}%)"
    )
    print(
        f"Runtime: {rt['total_processes']} procs ({rt['dev_processes_count']} dev) | "
        f"Ports: {len(rt['listening_ports'])} | Tmux: {len(rt['tmux_sessions'])}"
    )
    print("Top Processes:")
    for p in rt["top_processes"][:8]:
        tag = "[AGY]" if p["is_agy"] else ("[DEV]" if p["is_dev"] else "     ")
        print(f"  {tag} PID {p['pid']:>5} | CPU {p['cpu_pct']:5.1f}% | RAM {p['mem_mb']:6.1f}MB | {p['cmd'][:64]}")


def install_agy_hook(cfg: dict[str, Any]) -> int:
    """Safely configure Antigravity CLI statusLine hook in ~/.gemini/antigravity-cli/settings.json."""
    agy_dir = Path(cfg["antigravity_dir"])
    settings_path = agy_dir / "settings.json"
    hook_script = Path(__file__).resolve().parent / "agy_hook.py"

    data: dict[str, Any] = {}
    if settings_path.is_file():
        try:
            loaded = json.loads(settings_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, json.JSONDecodeError) as exc:
            print(f"Aviso: nao foi possivel ler {settings_path}: {exc}", file=sys.stderr)
            return 1
        backup = settings_path.with_suffix(".json.bak")
        try:
            backup.write_text(settings_path.read_text(encoding="utf-8"), encoding="utf-8")
        except OSError:
            pass

    data["statusLine"] = {
        "type": "command",
        "command": f"python3 {hook_script}",
        "enabled": True,
        "padding": 0,
        "stack_with_default": True,
    }

    try:
        agy_dir.mkdir(parents=True, exist_ok=True)
        tmp = settings_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(settings_path)
    except OSError as exc:
        print(f"Erro ao gravar {settings_path}: {exc}", file=sys.stderr)
        return 1

    print(f"Hook statusLine instalado em {settings_path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="dev-dashboard",
        description="Dashboard leve de Hardware, Antigravity Tokens e Runtime para TTY Linux.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--once", action="store_true", help="Imprime um snapshot em texto e sai")
    parser.add_argument("--json", action="store_true", help="Imprime um snapshot em JSON e sai")
    parser.add_argument("--web", action="store_true", help="Inicia o dashboard web leve em HTTP")
    parser.add_argument("--host", default=None, help="Host para --web (padrao: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=None, help="Porta para --web (padrao: 8787)")
    parser.add_argument("--ascii", action="store_true", help="Forca bordas ASCII puras no TUI")
    parser.add_argument("--install-hook", action="store_true", help="Configura o hook statusLine no Antigravity CLI")
    args = parser.parse_args(argv)

    cfg = load_config()
    if args.ascii:
        cfg["ascii_only"] = True

    if args.install_hook:
        return install_agy_hook(cfg)
    if args.json:
        print(json.dumps(collect_snapshot(cfg), indent=2, ensure_ascii=False))
        return 0
    if args.once:
        print_text_snapshot(collect_snapshot(cfg))
        return 0
    if args.web:
        return run_web_server(cfg, host=args.host, port=args.port)

    return run_tui(cfg)


if __name__ == "__main__":
    raise SystemExit(main())
