"""Runtime collector: active processes, listening ports, tmux sessions, and workspaces."""

from __future__ import annotations

import os
import pwd
import re
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

AGY_PROC_RE = re.compile(r"(^|[\s/])(agy|antigravity|language_server)(\s|$)")

DEV_KEYWORDS = (
    "agy",
    "antigravity",
    "language_server",
    "python",
    "node",
    "npm",
    "pnpm",
    "bun",
    "deno",
    "uvicorn",
    "gunicorn",
    "flask",
    "django",
    "vite",
    "next",
    "docker",
    "containerd",
    "podman",
    "postgres",
    "mysqld",
    "mariadbd",
    "redis",
    "mongod",
    "nginx",
    "caddy",
    "tmux",
    "git",
    "cargo",
    "rustc",
    "go",
    "gcc",
    "make",
    "ssh",
    "code",
    "nvim",
    "vim",
)


class RuntimeCollector:
    """Lightweight /proc-based process, port, tmux, and workspace inspector."""

    def __init__(self, projects_dir: str) -> None:
        self._projects_dir = Path(projects_dir)
        self._clk_tck = os.sysconf(os.sysconf_names["SC_CLK_TCK"])
        self._page_size = os.sysconf("SC_PAGE_SIZE")
        self._cpu_count = os.cpu_count() or 1
        self._mem_total_kb = self._read_mem_total_kb()
        self._prev_proc_ticks: dict[int, int] = {}
        self._prev_total_ticks: int = 0
        self._uid_cache: dict[int, str] = {}
        self._tmux_cache: list[dict[str, Any]] = []
        self._tmux_ts: float = 0.0
        self._ports_cache: list[dict[str, Any]] = []
        self._ports_ts: float = 0.0
        self._projects_cache: list[dict[str, str]] = []
        self._projects_ts: float = 0.0

    @staticmethod
    def _read_mem_total_kb() -> int:
        try:
            with open("/proc/meminfo", "r", encoding="utf-8") as fh:
                for line in fh:
                    if line.startswith("MemTotal:"):
                        return int(line.split()[1])
        except (OSError, ValueError, IndexError):
            pass
        return 1

    @staticmethod
    def _read_total_cpu_ticks() -> int:
        try:
            with open("/proc/stat", "r", encoding="utf-8") as fh:
                first = fh.readline().split()
                if first and first[0] == "cpu":
                    return sum(int(x) for x in first[1:])
        except (OSError, ValueError):
            pass
        return 0

    def _username(self, uid: int) -> str:
        if uid not in self._uid_cache:
            try:
                self._uid_cache[uid] = pwd.getpwuid(uid).pw_name
            except KeyError:
                self._uid_cache[uid] = str(uid)
        return self._uid_cache[uid]

    def _collect_processes(self) -> list[dict[str, Any]]:
        total_ticks = self._read_total_cpu_ticks()
        delta_total = total_ticks - self._prev_total_ticks if self._prev_total_ticks > 0 else 0
        new_ticks: dict[int, int] = {}
        procs: list[dict[str, Any]] = []

        try:
            entries = os.listdir("/proc")
        except OSError:
            return procs

        for entry in entries:
            if not entry.isdigit():
                continue
            pid = int(entry)
            pdir = f"/proc/{pid}"
            try:
                with open(f"{pdir}/stat", "r", encoding="utf-8", errors="replace") as fh:
                    stat_raw = fh.read()
                rparen = stat_raw.rfind(")")
                lparen = stat_raw.find("(")
                if lparen == -1 or rparen == -1:
                    continue
                comm = stat_raw[lparen + 1 : rparen]
                fields = stat_raw[rparen + 2 :].split()
                state = fields[0]
                utime = int(fields[11])
                stime = int(fields[12])
                rss_pages = int(fields[21])
                proc_ticks = utime + stime
                new_ticks[pid] = proc_ticks

                cpu_pct = 0.0
                if delta_total > 0 and pid in self._prev_proc_ticks:
                    d_proc = max(0, proc_ticks - self._prev_proc_ticks[pid])
                    cpu_pct = (d_proc / delta_total) * 100.0 * self._cpu_count

                rss_kb = (rss_pages * self._page_size) / 1024.0
                mem_pct = (rss_kb / self._mem_total_kb) * 100.0 if self._mem_total_kb else 0.0

                try:
                    with open(f"{pdir}/cmdline", "rb") as fh:
                        raw_cmd = fh.read().replace(b"\x00", b" ").decode("utf-8", errors="replace").strip()
                except OSError:
                    raw_cmd = ""

                # Skip pure kernel threads with 0 RSS and empty cmdline
                if not raw_cmd and rss_pages == 0:
                    continue

                cmd_display = raw_cmd or f"[{comm}]"
                try:
                    uid = os.stat(pdir).st_uid
                    user = self._username(uid)
                except OSError:
                    user = "?"

                lower_sig = f"{comm} {cmd_display}".lower()
                is_agy = bool(AGY_PROC_RE.search(comm.lower()) or AGY_PROC_RE.search(cmd_display.lower()))
                is_dev = is_agy or any(k in lower_sig for k in DEV_KEYWORDS)

                procs.append(
                    {
                        "pid": pid,
                        "user": user,
                        "comm": comm,
                        "state": state,
                        "cpu_pct": round(cpu_pct, 1),
                        "mem_mb": round(rss_kb / 1024.0, 1),
                        "mem_pct": round(mem_pct, 1),
                        "cmd": cmd_display[:120],
                        "is_dev": is_dev,
                        "is_agy": is_agy,
                    }
                )
            except (OSError, ValueError, IndexError):
                continue

        self._prev_proc_ticks = new_ticks
        self._prev_total_ticks = total_ticks
        return procs

    def _collect_listening_ports(self, now: float) -> list[dict[str, Any]]:
        if now - self._ports_ts < 4.0:
            return self._ports_cache

        ports: list[dict[str, Any]] = []
        seen: set[tuple[str, int]] = set()

        # First try ss -tulnp for process names; fallback to /proc/net/tcp{,6}
        try:
            out = subprocess.check_output(
                ["ss", "-tulnpH"],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=2,
            )
            for line in out.splitlines():
                parts = line.split()
                if len(parts) < 5:
                    continue
                proto = parts[0]
                local = parts[4]
                if ":" not in local:
                    continue
                addr, port_s = local.rsplit(":", 1)
                if not port_s.isdigit():
                    continue
                port = int(port_s)
                key = (proto, port)
                if key in seen:
                    continue
                seen.add(key)
                proc = ""
                if len(parts) >= 7:
                    raw_p = " ".join(parts[6:])
                    if '"' in raw_p:
                        proc = raw_p.split('"')[1]
                ports.append({"proto": proto, "addr": addr, "port": port, "proc": proc or "-"})
        except (OSError, subprocess.SubprocessError):
            pass

        if not ports:
            for proto, path in (("tcp", "/proc/net/tcp"), ("tcp6", "/proc/net/tcp6")):
                try:
                    with open(path, "r", encoding="utf-8") as fh:
                        next(fh, None)
                        for line in fh:
                            cols = line.split()
                            if len(cols) < 4 or cols[3] != "0A":  # 0A == LISTEN
                                continue
                            ip_hex, port_hex = cols[1].split(":", 1)
                            port = int(port_hex, 16)
                            key = (proto, port)
                            if key in seen:
                                continue
                            seen.add(key)
                            addr = "*"
                            if proto == "tcp" and len(ip_hex) == 8:
                                raw_bytes = bytes.fromhex(ip_hex)[::-1]
                                addr = socket.inet_ntoa(raw_bytes)
                            ports.append({"proto": proto, "addr": addr, "port": port, "proc": "-"})
                except (OSError, ValueError):
                    continue

        ports.sort(key=lambda p: p["port"])
        self._ports_cache = ports[:16]
        self._ports_ts = now
        return self._ports_cache

    def _collect_tmux(self, now: float) -> list[dict[str, Any]]:
        if now - self._tmux_ts < 4.0:
            return self._tmux_cache
        sessions: list[dict[str, Any]] = []
        try:
            out = subprocess.check_output(
                [
                    "tmux",
                    "list-sessions",
                    "-F",
                    "#{session_name}\t#{session_windows}\t#{session_attached}",
                ],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=2,
            )
            for line in out.splitlines():
                parts = line.split("\t")
                if len(parts) >= 3:
                    sessions.append(
                        {
                            "name": parts[0],
                            "windows": int(parts[1]) if parts[1].isdigit() else 1,
                            "attached": parts[2] == "1",
                        }
                    )
        except (OSError, subprocess.SubprocessError):
            pass
        self._tmux_cache = sessions
        self._tmux_ts = now
        return sessions

    def _collect_projects(self, now: float) -> list[dict[str, str]]:
        if now - self._projects_ts < 30.0 and self._projects_cache:
            return self._projects_cache
        projects: list[dict[str, str]] = []
        if self._projects_dir.is_dir():
            try:
                for entry in sorted(self._projects_dir.iterdir()):
                    if not entry.is_dir() or entry.name.startswith("."):
                        continue
                    branch = ""
                    head_file = entry / ".git" / "HEAD"
                    if head_file.is_file():
                        try:
                            ref = head_file.read_text(encoding="utf-8").strip()
                            if ref.startswith("ref: refs/heads/"):
                                branch = ref.split("ref: refs/heads/", 1)[1]
                            else:
                                branch = ref[:7]
                        except OSError:
                            pass
                    projects.append({"name": entry.name, "branch": branch})
            except OSError:
                pass
        self._projects_cache = projects
        self._projects_ts = now
        return projects

    def collect(self, sort_by: str = "cpu", dev_only: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        procs = self._collect_processes()
        agy_procs = [p for p in procs if p["is_agy"]]

        filtered = [p for p in procs if p["is_dev"]] if dev_only else procs
        if sort_by == "mem":
            filtered.sort(key=lambda p: (p["mem_mb"], p["cpu_pct"]), reverse=True)
        elif sort_by == "pid":
            filtered.sort(key=lambda p: p["pid"])
        else:
            filtered.sort(key=lambda p: (p["cpu_pct"], p["mem_mb"]), reverse=True)

        return {
            "total_processes": len(procs),
            "dev_processes_count": sum(1 for p in procs if p["is_dev"]),
            "agy_processes": agy_procs,
            "top_processes": filtered[:25],
            "listening_ports": self._collect_listening_ports(now),
            "tmux_sessions": self._collect_tmux(now),
            "projects": self._collect_projects(now),
        }
