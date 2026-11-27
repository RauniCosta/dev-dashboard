"""Full-screen lightweight curses TUI dashboard for Linux TTY1 and terminals."""

from __future__ import annotations

import collections
import curses
import locale
import os
import subprocess
import sys
import time
from datetime import datetime
from typing import Any

from dev_dashboard.agy_hook import format_tokens
from dev_dashboard.antigravity import AntigravityCollector
from dev_dashboard.config import CONFIG_PATH, load_config, save_config
from dev_dashboard.hardware import HardwareCollector
from dev_dashboard.runtime import RuntimeCollector


def format_uptime(seconds: int) -> str:
    days, rem = divmod(max(0, int(seconds)), 86400)
    hours, rem = divmod(rem, 3600)
    mins, _ = divmod(rem, 60)
    if days > 0:
        return f"{days}d {hours:02d}h{mins:02d}m"
    return f"{hours:02d}h{mins:02d}m"


def format_rate(kbps: float) -> str:
    if kbps >= 1024.0:
        return f"{kbps / 1024.0:.1f}MB/s"
    return f"{kbps:.0f}KB/s"


def format_age(seconds: int | None) -> str:
    if seconds is None:
        return "-"
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 86400:
        return f"{seconds // 3600}h"
    return f"{seconds // 86400}d"


class DashboardTUI:
    """Adaptive low-CPU curses TUI designed for Debian Linux TTY and SSH."""

    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        self.hw = HardwareCollector()
        self.rt = RuntimeCollector(cfg["projects_dir"])
        self.agy = AntigravityCollector(cfg["antigravity_dir"], cfg["token_limits"])
        self.sort_modes = ["cpu", "mem", "pid"]
        self.sort_idx = 0
        self.dev_only = False
        self.cpu_hist: collections.deque[float] = collections.deque(maxlen=24)
        self.ram_hist: collections.deque[float] = collections.deque(maxlen=24)
        self.ascii_only = bool(cfg.get("ascii_only", False)) or not self._supports_utf8()
        self.status_msg: str = ""
        self.status_msg_until: float = 0.0

    @staticmethod
    def _supports_utf8() -> bool:
        enc = (locale.getpreferredencoding(False) or "").lower()
        return "utf" in enc

    def _box_chars(self) -> dict[str, str]:
        if self.ascii_only:
            return {
                "tl": "+", "tr": "+", "bl": "+", "br": "+",
                "h": "-", "v": "|", "fill": "#", "empty": ".",
                "spark": " .:-=+*#%@",
            }
        return {
            "tl": "┌", "tr": "┐", "bl": "└", "br": "┘",
            "h": "─", "v": "│", "fill": "█", "empty": "░",
            "spark": " ▁▂▃▄▅▆▇█",
        }

    def _set_msg(self, text: str, duration: float = 4.0) -> None:
        self.status_msg = text
        self.status_msg_until = time.monotonic() + duration

    @staticmethod
    def _init_colors() -> None:
        if not curses.has_colors():
            return
        curses.start_color()
        try:
            curses.use_default_colors()
            bg = -1
        except curses.error:
            bg = curses.COLOR_BLACK

        curses.init_pair(1, curses.COLOR_CYAN, bg)      # Accent / headers
        curses.init_pair(2, curses.COLOR_GREEN, bg)     # OK / low usage
        curses.init_pair(3, curses.COLOR_YELLOW, bg)    # Warn / medium usage
        curses.init_pair(4, curses.COLOR_RED, bg)       # High / critical
        curses.init_pair(5, curses.COLOR_MAGENTA, bg)   # Antigravity highlight
        curses.init_pair(6, curses.COLOR_BLACK, curses.COLOR_CYAN)   # Top header bar
        curses.init_pair(7, curses.COLOR_BLACK, curses.COLOR_WHITE)  # Footer bar
        curses.init_pair(8, curses.COLOR_WHITE, bg)     # Dim/normal

    @staticmethod
    def _pct_attr(pct: float, warn: float = 70.0, crit: float = 88.0) -> int:
        if not curses.has_colors():
            return curses.A_NORMAL
        if pct >= crit:
            return curses.color_pair(4) | curses.A_BOLD
        if pct >= warn:
            return curses.color_pair(3) | curses.A_BOLD
        return curses.color_pair(2)

    @staticmethod
    def _safe_add(win: Any, y: int, x: int, text: str, attr: int = 0) -> None:
        max_y, max_x = win.getmaxyx()
        if y < 0 or y >= max_y or x >= max_x:
            return
        avail = max_x - x
        if y == max_y - 1:
            avail -= 1  # Never write to bottom-right corner in curses
        if avail <= 0:
            return
        try:
            win.addnstr(y, x, text, avail, attr)
        except curses.error:
            pass

    def _draw_bar(
        self,
        win: Any,
        y: int,
        x: int,
        width: int,
        pct: float,
        warn: float = 70.0,
        crit: float = 88.0,
    ) -> None:
        if width < 3:
            return
        bc = self._box_chars()
        clamped = max(0.0, min(100.0, pct))
        filled = int(round((clamped / 100.0) * width))
        filled = max(0, min(width, filled))
        bar_filled = bc["fill"] * filled
        bar_empty = bc["empty"] * (width - filled)
        self._safe_add(win, y, x, bar_filled, self._pct_attr(clamped, warn, crit))
        self._safe_add(win, y, x + filled, bar_empty, curses.A_DIM)

    def _sparkline(self, values: collections.deque[float], width: int) -> str:
        if width <= 0:
            return ""
        chars = self._box_chars()["spark"]
        data = list(values)[-width:]
        out = []
        for v in data:
            idx = int(round((max(0.0, min(100.0, v)) / 100.0) * (len(chars) - 1)))
            out.append(chars[idx])
        return "".join(out).rjust(width)

    def _draw_box(self, win: Any, y: int, x: int, h: int, w: int, title: str, title_pair: int = 1) -> None:
        if h < 2 or w < 4:
            return
        bc = self._box_chars()
        border_attr = curses.color_pair(title_pair) if curses.has_colors() else curses.A_NORMAL
        top = bc["tl"] + bc["h"] * (w - 2) + bc["tr"]
        bot = bc["bl"] + bc["h"] * (w - 2) + bc["br"]
        self._safe_add(win, y, x, top, border_attr)
        self._safe_add(win, y + h - 1, x, bot, border_attr)
        for row in range(y + 1, y + h - 1):
            self._safe_add(win, row, x, bc["v"], border_attr)
            self._safe_add(win, row, x + w - 1, bc["v"], border_attr)
        if title:
            label = f" {title} "
            self._safe_add(win, y, x + 2, label[: max(0, w - 4)], border_attr | curses.A_BOLD)

    def _draw_header(self, win: Any, w: int, hw: dict[str, Any]) -> None:
        bar_attr = curses.color_pair(6) | curses.A_BOLD if curses.has_colors() else curses.A_REVERSE
        self._safe_add(win, 0, 0, " " * max(0, w - 1), bar_attr)

        clock = datetime.now().strftime("%H:%M:%S")
        up = format_uptime(hw["uptime_seconds"])
        bat = hw["battery"]
        bat_str = ""
        if bat.get("present"):
            ac = "AC" if bat.get("ac_online") else "BAT"
            bat_str = f" | {ac}:{bat['capacity_pct']}%"
        temp = hw.get("peak_temp_c")
        temp_str = f" | {temp:.0f}C" if temp is not None else ""

        left = f" DEV DASHBOARD :: {hw['hostname']} ({hw['primary_ip']})"
        right = f"UP {up}{temp_str}{bat_str} | {clock} "
        self._safe_add(win, 0, 0, left, bar_attr)
        if w > len(right) + 2:
            self._safe_add(win, 0, max(len(left) + 1, w - len(right) - 1), right, bar_attr)

    def _draw_hardware_panel(
        self, win: Any, y: int, x: int, h: int, w: int, hw: dict[str, Any]
    ) -> None:
        self._draw_box(win, y, x, h, w, "HARDWARE & RECURSOS", title_pair=1)
        inner_w = w - 4
        if inner_w < 20 or h < 4:
            return

        r = y + 1
        max_r = y + h - 1
        cpu = hw["cpu"]
        mem = hw["memory"]
        disks = hw["disks"]
        dio = hw["disk_io"]
        nets = hw["network"]
        thermals = hw["thermals"]

        # Row 1: CPU total + sparkline
        if r < max_r:
            pct = cpu["total_pct"]
            avg_mhz = sum(cpu["freq_mhz"]) / len(cpu["freq_mhz"]) if cpu["freq_mhz"] else 0.0
            mhz_s = f"{avg_mhz / 1000:.2f}GHz" if avg_mhz >= 1000 else (f"{avg_mhz:.0f}MHz" if avg_mhz else "")
            self._safe_add(win, r, x + 2, "CPU ", curses.A_BOLD)
            bar_w = max(8, min(18, inner_w - 28))
            self._draw_bar(win, r, x + 6, bar_w, pct)
            info = f" {pct:5.1f}% {mhz_s}"
            self._safe_add(win, r, x + 6 + bar_w, info, self._pct_attr(pct))
            spark_avail = inner_w - (4 + bar_w + len(info) + 1)
            if spark_avail >= 6:
                sp = self._sparkline(self.cpu_hist, min(14, spark_avail))
                self._safe_add(win, r, x + w - 2 - len(sp), sp, curses.color_pair(1))
            r += 1

        # Row 2: Per-core + Load
        if r < max_r:
            cores = cpu["per_core_pct"]
            core_parts = [f"C{i}:{v:4.0f}%" for i, v in enumerate(cores[:4])]
            load_s = f"Load {cpu['load_1m']:.2f} {cpu['load_5m']:.2f} {cpu['load_15m']:.2f}"
            line = f"{' '.join(core_parts)} | {load_s}"
            self._safe_add(win, r, x + 2, line[:inner_w], curses.A_DIM)
            r += 1

        # Row 3: RAM
        if r < max_r:
            used_gb = mem["used_mb"] / 1024.0
            tot_gb = mem["total_mb"] / 1024.0
            self._safe_add(win, r, x + 2, "RAM ", curses.A_BOLD)
            bar_w = max(8, min(18, inner_w - 28))
            self._draw_bar(win, r, x + 6, bar_w, mem["used_pct"], warn=75.0, crit=90.0)
            info = f" {mem['used_pct']:5.1f}% {used_gb:.2f}/{tot_gb:.2f}G"
            self._safe_add(win, r, x + 6 + bar_w, info[: max(0, inner_w - 4 - bar_w)], self._pct_attr(mem["used_pct"], 75, 90))
            r += 1

        # Row 4: Swap & Cache
        if r < max_r:
            sw_used = mem["swap_used_mb"] / 1024.0
            sw_tot = mem["swap_total_mb"] / 1024.0
            cache_g = mem["cached_mb"] / 1024.0
            self._safe_add(win, r, x + 2, "SWP ", curses.A_BOLD)
            bar_w = max(8, min(18, inner_w - 28))
            self._draw_bar(win, r, x + 6, bar_w, mem["swap_pct"], warn=50.0, crit=80.0)
            info = f" {mem['swap_pct']:4.0f}% {sw_used:.1f}/{sw_tot:.1f}G Buf:{cache_g:.1f}G"
            self._safe_add(win, r, x + 6 + bar_w, info[: max(0, inner_w - 4 - bar_w)], curses.A_DIM)
            r += 1

        # Disks
        for d in disks[:2]:
            if r >= max_r:
                break
            label = f"DSK {d['mount'][:5]:<5}"
            self._safe_add(win, r, x + 2, label, curses.A_BOLD)
            bar_w = max(6, min(14, inner_w - 30))
            self._draw_bar(win, r, x + 12, bar_w, d["used_pct"], warn=80.0, crit=92.0)
            info = f" {d['used_pct']:4.0f}% {d['used_gb']:.0f}/{d['total_gb']:.0f}G"
            self._safe_add(win, r, x + 12 + bar_w, info[: max(0, inner_w - 10 - bar_w)], curses.A_NORMAL)
            r += 1

        # Disk I/O + Thermals
        if r < max_r:
            t_str = " ".join(f"{t['name'][:6]}:{t['temp_c']:.0f}C" for t in thermals[:2])
            io_str = f"I/O R:{format_rate(dio['read_kbps'])} W:{format_rate(dio['write_kbps'])}"
            line = f"{io_str} | {t_str}" if t_str else io_str
            self._safe_add(win, r, x + 2, line[:inner_w], curses.A_DIM)
            r += 1

        # Network interfaces
        for net in nets[:2]:
            if r >= max_r:
                break
            st_attr = curses.color_pair(2) if net["state"] == "UP" else curses.A_DIM
            prefix = f"NET {net['name'][:8]:<8} {net['state'][:4]:<4}"
            self._safe_add(win, r, x + 2, prefix, st_attr)
            ip_s = f" {net['ipv4']}" if net["ipv4"] != "-" else ""
            rest = f"{ip_s} D:{format_rate(net['rx_kbps'])} U:{format_rate(net['tx_kbps'])}"
            self._safe_add(win, r, x + 2 + len(prefix), rest[: max(0, inner_w - len(prefix))], curses.A_NORMAL)
            r += 1

    def _draw_antigravity_panel(
        self, win: Any, y: int, x: int, h: int, w: int, agy: dict[str, Any]
    ) -> None:
        self._draw_box(win, y, x, h, w, "ANTIGRAVITY :: TOKENS & LIMITES", title_pair=5)
        inner_w = w - 4
        if inner_w < 20 or h < 4:
            return

        r = y + 1
        max_r = y + h - 1
        state = agy["state"]
        sess = agy.get("active_session")
        usage = agy["usage"]
        th = agy["thresholds"]

        # Row 1: State, Data source, Running PIDs
        if r < max_r:
            st_attr = (
                curses.color_pair(2) | curses.A_BOLD
                if state in ("RUNNING", "ACTIVE")
                else curses.A_DIM
            )
            dot = "*" if self.ascii_only else "●"
            src_lbl = agy.get("source_label", "Logs" if agy["hook_installed"] else "Aguard.")
            has_src = agy.get("data_source", "none") != "none" or agy["hook_installed"]
            src_attr = curses.color_pair(2) if has_src else curses.color_pair(3)
            self._safe_add(win, r, x + 2, f"{dot} {state:<7}", st_attr)
            self._safe_add(win, r, x + 12, f"PIDs:{agy['running_processes']} ", curses.A_NORMAL)
            self._safe_add(win, r, x + 20, f"Src:{src_lbl}", src_attr)
            age_s = f"Sync:{format_age(agy.get('last_update_age_s'))}"
            self._safe_add(win, r, x + w - 2 - len(age_s), age_s, curses.A_DIM)
            r += 1

        # Row 2: Active model & session info
        if r < max_r:
            if sess:
                model = sess.get("model", "unknown")
                eff = f" ({sess['effort']})" if sess.get("effort") else ""
                ws_name = os.path.basename(sess.get("workspace", "").rstrip("/"))
                turns = sess.get("turns")
                extra = f" | WS:{ws_name}" if ws_name else (f" | {turns}t" if turns else "")
                line = f"Modelo: {model}{eff}{extra}"
            else:
                line = "Modelo: aguardando sessao (abra agy com [a])"
            self._safe_add(win, r, x + 2, line[:inner_w], curses.color_pair(5) if sess else curses.A_DIM)
            r += 1

        # Row 3: Context Window bar
        if r < max_r:
            if sess:
                ctx_pct = float(sess.get("used_percentage", 0.0))
                ctx_tok = int(
                    sess.get("context_tokens")
                    or (int(sess.get("total_input_tokens", 0)) + int(sess.get("total_output_tokens", 0)))
                )
                ctx_max = int(sess.get("context_window_size", 0))
                self._safe_add(win, r, x + 2, "CTX ", curses.A_BOLD)
                bar_w = max(8, min(16, inner_w - 28))
                self._draw_bar(win, r, x + 6, bar_w, ctx_pct, warn=th["context_warn_pct"], crit=90.0)
                max_s = f"/{format_tokens(ctx_max)}" if ctx_max > 0 else ""
                info = f" {ctx_pct:4.1f}% {format_tokens(ctx_tok)}{max_s}"
                self._safe_add(win, r, x + 6 + bar_w, info[: max(0, inner_w - 4 - bar_w)], self._pct_attr(ctx_pct, th["context_warn_pct"], 90))
            else:
                self._safe_add(win, r, x + 2, "CTX  Sem telemetria ativa ainda", curses.A_DIM)
            r += 1

        # Rolling windows: 5h, Today, 7d (effective In+Out vs local budget)
        windows = [
            ("5H  ", usage["window_5h"]),
            ("DIA ", usage["today"]),
            ("7D  ", usage["window_7d"]),
        ]
        for label, bucket in windows:
            if r >= max_r:
                break
            pct = float(bucket["used_pct"])
            tot = format_tokens(bucket["total_tokens"])
            lim = format_tokens(bucket["limit_tokens"])
            self._safe_add(win, r, x + 2, label, curses.A_BOLD)
            bar_w = max(8, min(16, inner_w - 28))
            self._draw_bar(win, r, x + 6, bar_w, pct, warn=th["quota_warn_pct"], crit=95.0)
            info = f" {pct:4.1f}% {tot}/{lim}"
            self._safe_add(win, r, x + 6 + bar_w, info[: max(0, inner_w - 4 - bar_w)], self._pct_attr(pct, th["quota_warn_pct"], 95))
            r += 1

        # Bottom summary lines inside Antigravity panel
        if r < max_r:
            w5 = usage["window_5h"]
            cache_s = f" | C:{format_tokens(w5.get('cache_read_tokens', 0))}" if w5.get("cache_read_tokens", 0) else ""
            rel_s = ""
            if w5.get("next_release_s") is not None:
                rm_h, rm_m = divmod(int(w5["next_release_s"]) // 60, 60)
                rel_s = f" | Lib:{rm_h}h{rm_m:02d}m"
            line = (
                f"5h In:{format_tokens(w5['input_tokens'])} Out:{format_tokens(w5['output_tokens'])}"
                f"{cache_s}{rel_s}"
            )
            self._safe_add(win, r, x + 2, line[:inner_w], curses.A_DIM)
            r += 1

        if r < max_r:
            has_src = agy.get("data_source", "none") != "none" or agy["hook_installed"]
            tip = (
                "Meta local (In+Out) | Cota real: /usage"
                if has_src
                else "Aguardando conversas do Antigravity ([a])"
            )
            self._safe_add(win, r, x + 2, tip[:inner_w], curses.A_DIM)

    def _draw_runtime_panel(
        self, win: Any, y: int, x: int, h: int, w: int, rt: dict[str, Any]
    ) -> None:
        sort_name = self.sort_modes[self.sort_idx].upper()
        filt_name = "DEV+AGY" if self.dev_only else "TODOS"
        title = f"EM EXECUCAO AGORA  [Ordem:{sort_name} | Filtro:{filt_name}]"
        self._draw_box(win, y, x, h, w, title, title_pair=2)
        inner_w = w - 4
        if inner_w < 20 or h < 4:
            return

        r = y + 1
        max_r = y + h - 1

        # Summary strip: Ports, Tmux, Projects
        if r < max_r:
            ports = rt["listening_ports"]
            port_s = (
                " ".join(f":{p['port']}({p['proc'][:8]})" if p["proc"] != "-" else f":{p['port']}" for p in ports[:6])
                if ports
                else "nenhuma"
            )
            tmux = rt["tmux_sessions"]
            tmux_s = (
                " ".join(f"{s['name']}({s['windows']}w)" for s in tmux[:3])
                if tmux
                else "nenhuma"
            )
            summary = f"Procs:{rt['total_processes']}(Dev:{rt['dev_processes_count']}) | Tmux:{tmux_s} | Portas:{port_s}"
            self._safe_add(win, r, x + 2, summary[:inner_w], curses.color_pair(1))
            r += 1

        # Projects strip (if enough height)
        if h >= 10 and r < max_r and rt["projects"]:
            projs = "  ".join(
                f"{p['name']}({p['branch']})" if p["branch"] else p["name"]
                for p in rt["projects"][:6]
            )
            self._safe_add(win, r, x + 2, f"Projetos: {projs}"[:inner_w], curses.A_DIM)
            r += 1

        # Process table header
        if r < max_r:
            hdr = f"{'PID':>6} {'USER':<8} {'CPU%':>5} {'RAM MB':>7} {'S':>1} {'COMANDO'}"
            self._safe_add(win, r, x + 2, hdr[:inner_w], curses.A_BOLD | curses.A_UNDERLINE)
            r += 1

        # Process rows
        cmd_w = max(8, inner_w - 32)
        for proc in rt["top_processes"]:
            if r >= max_r:
                break
            row_txt = (
                f"{proc['pid']:>6} {proc['user'][:8]:<8} {proc['cpu_pct']:5.1f} "
                f"{proc['mem_mb']:7.1f} {proc['state']:>1} {proc['cmd'][:cmd_w]}"
            )
            if proc["is_agy"]:
                attr = curses.color_pair(5) | curses.A_BOLD
            elif proc["is_dev"]:
                attr = curses.color_pair(2)
            else:
                attr = curses.A_NORMAL
            self._safe_add(win, r, x + 2, row_txt[:inner_w], attr)
            r += 1

    def _draw_footer(self, win: Any, h: int, w: int) -> None:
        bar_attr = curses.color_pair(7) if curses.has_colors() else curses.A_REVERSE
        self._safe_add(win, h - 1, 0, " " * max(0, w - 1), bar_attr)
        if self.status_msg and time.monotonic() < self.status_msg_until:
            msg = f" {self.status_msg}"
        else:
            msg = " [a] Agy  [s] Shell  [t] Tmux  [p] Ordem  [f] Filtro  [c] Limites  [r] Atualiz.  [q] Sair"
        self._safe_add(win, h - 1, 0, msg[: max(0, w - 1)], bar_attr)

    def _run_external(self, stdscr: Any, cmd: list[str], cwd: str | None = None) -> None:
        """Cleanly suspend curses, run an interactive program on the TTY, and resume."""
        curses.def_prog_mode()
        curses.endwin()
        try:
            subprocess.run(cmd, cwd=cwd, check=False)
        except OSError as exc:
            self._set_msg(f"Erro ao executar {' '.join(cmd)}: {exc}")
        finally:
            curses.reset_prog_mode()
            stdscr.clear()
            stdscr.refresh()
            curses.curs_set(0)

    def _edit_limits_modal(self, stdscr: Any) -> None:
        """Inline TUI dialog to adjust Antigravity 5h/Daily/Weekly token limits."""
        h, w = stdscr.getmaxyx()
        mh, mw = min(13, h - 2), min(56, w - 4)
        if mh < 9 or mw < 34:
            self._set_msg("Tela pequena demais para editar limites.")
            return
        my, mx = (h - mh) // 2, (w - mw) // 2
        win = curses.newwin(mh, mw, my, mx)
        win.keypad(True)

        limits = self.cfg["token_limits"]
        fields = [
            ("Limite 5 horas (tokens)", "rolling_5h_tokens"),
            ("Limite diario  (tokens)", "daily_tokens"),
            ("Limite semanal (tokens)", "weekly_tokens"),
        ]
        curses.echo()
        curses.curs_set(1)
        stdscr.nodelay(False)
        try:
            for idx, (label, key) in enumerate(fields):
                win.erase()
                win.box()
                self._safe_add(win, 1, 2, "CONFIGURAR LIMITES DE TOKENS", curses.A_BOLD)
                self._safe_add(win, 3, 2, f"{label}:")
                cur_val = limits.get(key, 0)
                self._safe_add(win, 4, 2, f"Atual: {cur_val:,}  (Enter mantem, ex: 2000000)")
                self._safe_add(win, 6, 2, "Novo valor > ")
                self._safe_add(win, mh - 2, 2, f"Passo {idx + 1}/{len(fields)} | Salvo em {CONFIG_PATH.name}", curses.A_DIM)
                win.refresh()
                raw = win.getstr(6, 15, 16).decode("utf-8", errors="ignore").strip()
                if raw:
                    cleaned = raw.lower().replace("_", "").replace(",", "").replace(".", "")
                    mult = 1
                    if cleaned.endswith("m"):
                        mult = 1_000_000
                        cleaned = cleaned[:-1]
                    elif cleaned.endswith("k"):
                        mult = 1_000
                        cleaned = cleaned[:-1]
                    if cleaned.isdigit() and int(cleaned) > 0:
                        limits[key] = int(cleaned) * mult
            if save_config(self.cfg):
                self.agy.update_limits(self.cfg["token_limits"])
                self._set_msg("Limites de tokens salvos com sucesso!")
            else:
                self._set_msg("Nao foi possivel salvar config.json.")
        except curses.error:
            pass
        finally:
            curses.noecho()
            curses.curs_set(0)
            stdscr.nodelay(True)
            stdscr.clear()

    def render_once(self, stdscr: Any, hw: dict[str, Any], agy: dict[str, Any], rt: dict[str, Any]) -> None:
        stdscr.erase()
        h, w = stdscr.getmaxyx()
        if h < 12 or w < 44:
            self._safe_add(stdscr, 0, 0, f"Terminal pequeno ({w}x{h}). Minimo: 44x12.")
            stdscr.refresh()
            return

        self._draw_header(stdscr, w, hw)

        body_top = 1
        body_h = h - 2  # reserve header (1) + footer (1)

        if w >= 92 and body_h >= 16:
            # 2-column top row (Hardware + Antigravity), full-width Runtime below
            top_h = min(11, max(8, body_h // 2))
            left_w = w // 2
            right_w = w - left_w
            self._draw_hardware_panel(stdscr, body_top, 0, top_h, left_w, hw)
            self._draw_antigravity_panel(stdscr, body_top, left_w, top_h, right_w, agy)
            self._draw_runtime_panel(stdscr, body_top + top_h, 0, body_h - top_h, w, rt)
        else:
            # Compact vertical stack for classic 80x24 TTY screens
            hw_h = max(6, min(9, body_h // 3))
            agy_h = max(6, min(9, body_h // 3))
            rt_h = max(4, body_h - hw_h - agy_h)
            self._draw_hardware_panel(stdscr, body_top, 0, hw_h, w, hw)
            self._draw_antigravity_panel(stdscr, body_top + hw_h, 0, agy_h, w, agy)
            self._draw_runtime_panel(stdscr, body_top + hw_h + agy_h, 0, rt_h, w, rt)

        self._draw_footer(stdscr, h, w)
        stdscr.refresh()

    def run(self, stdscr: Any) -> None:
        curses.curs_set(0)
        stdscr.nodelay(True)
        stdscr.keypad(True)
        self._init_colors()

        refresh_s = max(0.5, float(self.cfg.get("refresh_seconds", 1.5)))
        last_collect = 0.0
        hw_data: dict[str, Any] = {}
        rt_data: dict[str, Any] = {}
        agy_data: dict[str, Any] = {}

        while True:
            now = time.monotonic()
            if now - last_collect >= refresh_s or not hw_data:
                hw_data = self.hw.collect()
                rt_data = self.rt.collect(
                    sort_by=self.sort_modes[self.sort_idx],
                    dev_only=self.dev_only,
                )
                agy_data = self.agy.collect(rt_data.get("agy_processes"))
                self.cpu_hist.append(hw_data["cpu"]["total_pct"])
                self.ram_hist.append(hw_data["memory"]["used_pct"])
                last_collect = now
                self.render_once(stdscr, hw_data, agy_data, rt_data)

            ch = stdscr.getch()
            if ch == -1:
                time.sleep(0.08)
                continue

            if ch in (ord("q"), ord("Q")):
                break
            elif ch in (ord("r"), ord("R"), curses.KEY_RESIZE):
                last_collect = 0.0
            elif ch in (ord("p"), ord("P")):
                self.sort_idx = (self.sort_idx + 1) % len(self.sort_modes)
                self._set_msg(f"Ordenacao: {self.sort_modes[self.sort_idx].upper()}")
                last_collect = 0.0
            elif ch in (ord("f"), ord("F")):
                self.dev_only = not self.dev_only
                self._set_msg("Filtro: Somente Dev + Antigravity" if self.dev_only else "Filtro: Todos os processos")
                last_collect = 0.0
            elif ch in (ord("c"), ord("C")):
                self._edit_limits_modal(stdscr)
                last_collect = 0.0
            elif ch in (ord("a"), ord("A")):
                proj = self.cfg.get("projects_dir")
                cwd = proj if proj and os.path.isdir(proj) else os.path.expanduser("~")
                self._run_external(stdscr, ["agy"], cwd=cwd)
                last_collect = 0.0
            elif ch in (ord("s"), ord("S")):
                shell = os.environ.get("SHELL", "/bin/bash")
                self._run_external(stdscr, [shell, "-l"])
                last_collect = 0.0
            elif ch in (ord("t"), ord("T")):
                self._run_external(stdscr, ["tmux", "new-session", "-A", "-s", "dev"])
                last_collect = 0.0


def run_tui(cfg: dict[str, Any] | None = None) -> int:
    locale.setlocale(locale.LC_ALL, "")
    active_cfg = cfg if cfg is not None else load_config()
    app = DashboardTUI(active_cfg)
    try:
        curses.wrapper(app.run)
    except KeyboardInterrupt:
        return 0
    return 0
