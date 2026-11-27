"""Zero-dependency Linux hardware metrics collector reading /proc and /sys."""

from __future__ import annotations

import os
import platform
import socket
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class CpuSnapshot:
    total_pct: float = 0.0
    per_core_pct: list[float] = field(default_factory=list)
    core_count: int = 1
    model: str = "Unknown CPU"
    freq_mhz: list[float] = field(default_factory=list)
    load_1m: float = 0.0
    load_5m: float = 0.0
    load_15m: float = 0.0
    tasks_running: int = 0
    tasks_total: int = 0


@dataclass
class MemorySnapshot:
    total_mb: float = 0.0
    used_mb: float = 0.0
    available_mb: float = 0.0
    cached_mb: float = 0.0
    used_pct: float = 0.0
    swap_total_mb: float = 0.0
    swap_used_mb: float = 0.0
    swap_pct: float = 0.0


@dataclass
class DiskPartition:
    mount: str
    device: str
    total_gb: float
    used_gb: float
    free_gb: float
    used_pct: float


@dataclass
class DiskIoSnapshot:
    read_kbps: float = 0.0
    write_kbps: float = 0.0


@dataclass
class NetInterface:
    name: str
    state: str
    ipv4: str
    rx_kbps: float
    tx_kbps: float
    rx_total_mb: float
    tx_total_mb: float


@dataclass
class ThermalSensor:
    name: str
    temp_c: float


@dataclass
class BatterySnapshot:
    present: bool = False
    capacity_pct: int = 0
    status: str = "Unknown"
    ac_online: bool | None = None


class HardwareCollector:
    """Stateful lightweight collector computing accurate delta rates from /proc."""

    def __init__(self) -> None:
        self._prev_cpu: dict[str, tuple[int, int]] = {}
        self._prev_net: dict[str, tuple[int, int]] = {}
        self._prev_net_ts: float = 0.0
        self._prev_disk: tuple[int, int] | None = None
        self._prev_disk_ts: float = 0.0
        self._cpu_model: str = self._read_cpu_model()
        self._os_pretty: str = self._read_os_pretty()
        self._hostname: str = socket.gethostname()
        self._ip_cache: dict[str, str] = {}
        self._ip_cache_ts: float = 0.0
        # Prime initial CPU ticks so the very first UI frame has meaningful data.
        self._prev_cpu = self._read_cpu_ticks()

    @staticmethod
    def _read_cpu_model() -> str:
        try:
            with open("/proc/cpuinfo", "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if line.lower().startswith("model name"):
                        parts = line.split(":", 1)
                        if len(parts) == 2:
                            name = parts[1].strip()
                            for junk in ("(R)", "(TM)", "CPU "):
                                name = name.replace(junk, "")
                            return " ".join(name.split())
        except OSError:
            pass
        return platform.processor() or "CPU"

    @staticmethod
    def _read_os_pretty() -> str:
        try:
            with open("/etc/os-release", "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if line.startswith("PRETTY_NAME="):
                        return line.split("=", 1)[1].strip().strip('"')
        except OSError:
            pass
        return f"{platform.system()} {platform.release()}"

    @staticmethod
    def _read_cpu_ticks() -> dict[str, tuple[int, int]]:
        ticks: dict[str, tuple[int, int]] = {}
        try:
            with open("/proc/stat", "r", encoding="utf-8") as fh:
                for line in fh:
                    if not line.startswith("cpu"):
                        break
                    parts = line.split()
                    label = parts[0]
                    vals = [int(v) for v in parts[1:]]
                    idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
                    total = sum(vals)
                    ticks[label] = (idle, total)
        except (OSError, ValueError):
            pass
        return ticks

    def _collect_cpu(self) -> CpuSnapshot:
        cur = self._read_cpu_ticks()
        total_pct = 0.0
        per_core: list[float] = []

        def calc(label: str) -> float:
            if label not in cur or label not in self._prev_cpu:
                return 0.0
            idle_prev, tot_prev = self._prev_cpu[label]
            idle_cur, tot_cur = cur[label]
            d_tot = tot_cur - tot_prev
            d_idle = idle_cur - idle_prev
            if d_tot <= 0:
                return 0.0
            return max(0.0, min(100.0, (1.0 - d_idle / d_tot) * 100.0))

        if "cpu" in cur:
            total_pct = calc("cpu")

        core_labels = sorted(
            [k for k in cur if k != "cpu" and k[3:].isdigit()],
            key=lambda x: int(x[3:]),
        )
        for lbl in core_labels:
            per_core.append(calc(lbl))

        self._prev_cpu = cur

        # Frequencies
        freqs: list[float] = []
        cpu_sys = Path("/sys/devices/system/cpu")
        for idx in range(len(core_labels) or (os.cpu_count() or 1)):
            fpath = cpu_sys / f"cpu{idx}" / "cpufreq" / "scaling_cur_freq"
            try:
                khz = int(fpath.read_text(encoding="utf-8").strip())
                freqs.append(khz / 1000.0)
            except (OSError, ValueError):
                pass
        if not freqs:
            try:
                with open("/proc/cpuinfo", "r", encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        if line.lower().startswith("cpu mhz"):
                            freqs.append(float(line.split(":", 1)[1].strip()))
            except (OSError, ValueError):
                pass

        # Load average & task count
        l1 = l5 = l15 = 0.0
        t_run = t_tot = 0
        try:
            parts = Path("/proc/loadavg").read_text(encoding="utf-8").split()
            l1, l5, l15 = float(parts[0]), float(parts[1]), float(parts[2])
            if "/" in parts[3]:
                r_s, tot_s = parts[3].split("/", 1)
                t_run, t_tot = int(r_s), int(tot_s)
        except (OSError, ValueError, IndexError):
            pass

        return CpuSnapshot(
            total_pct=round(total_pct, 1),
            per_core_pct=[round(x, 1) for x in per_core],
            core_count=len(core_labels) or (os.cpu_count() or 1),
            model=self._cpu_model,
            freq_mhz=[round(f, 0) for f in freqs],
            load_1m=l1,
            load_5m=l5,
            load_15m=l15,
            tasks_running=t_run,
            tasks_total=t_tot,
        )

    @staticmethod
    def _collect_memory() -> MemorySnapshot:
        info: dict[str, int] = {}
        try:
            with open("/proc/meminfo", "r", encoding="utf-8") as fh:
                for line in fh:
                    if ":" not in line:
                        continue
                    key, val = line.split(":", 1)
                    parts = val.strip().split()
                    if parts and parts[0].isdigit():
                        info[key] = int(parts[0])  # KiB
        except OSError:
            return MemorySnapshot()

        total_kb = info.get("MemTotal", 0)
        avail_kb = info.get("MemAvailable", info.get("MemFree", 0))
        cached_kb = info.get("Cached", 0) + info.get("Buffers", 0)
        used_kb = max(0, total_kb - avail_kb)
        swap_total_kb = info.get("SwapTotal", 0)
        swap_free_kb = info.get("SwapFree", 0)
        swap_used_kb = max(0, swap_total_kb - swap_free_kb)

        return MemorySnapshot(
            total_mb=round(total_kb / 1024.0, 1),
            used_mb=round(used_kb / 1024.0, 1),
            available_mb=round(avail_kb / 1024.0, 1),
            cached_mb=round(cached_kb / 1024.0, 1),
            used_pct=round((used_kb / total_kb) * 100.0, 1) if total_kb else 0.0,
            swap_total_mb=round(swap_total_kb / 1024.0, 1),
            swap_used_mb=round(swap_used_kb / 1024.0, 1),
            swap_pct=round((swap_used_kb / swap_total_kb) * 100.0, 1) if swap_total_kb else 0.0,
        )

    @staticmethod
    def _collect_disks() -> list[DiskPartition]:
        partitions: list[DiskPartition] = []
        seen_devices: set[str] = set()
        seen_mounts: set[str] = set()

        candidates: list[tuple[str, str]] = []
        try:
            with open("/proc/mounts", "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    parts = line.split()
                    if len(parts) < 3:
                        continue
                    dev, mount, fstype = parts[0], parts[1], parts[2]
                    if not dev.startswith("/dev/"):
                        continue
                    if fstype in ("squashfs", "tmpfs", "devtmpfs", "overlay", "iso9660"):
                        continue
                    if any(mount.startswith(p) for p in ("/boot/efi", "/snap", "/run", "/sys", "/proc", "/dev")):
                        continue
                    candidates.append((dev, mount))
        except OSError:
            candidates = [("root", "/"), ("home", "/home")]

        # Prefer canonical short mountpoints (/, /home, /var, /mnt/...)
        candidates.sort(key=lambda item: (len(item[1]), item[1]))
        for dev, mount in candidates:
            if dev in seen_devices or mount in seen_mounts:
                continue
            try:
                st = os.statvfs(mount)
            except OSError:
                continue
            total = st.f_blocks * st.f_frsize
            if total <= 0:
                continue
            free = st.f_bavail * st.f_frsize
            used = max(0, total - st.f_bfree * st.f_frsize)
            pct = (used / total) * 100.0 if total else 0.0
            seen_devices.add(dev)
            seen_mounts.add(mount)
            partitions.append(
                DiskPartition(
                    mount=mount,
                    device=Path(dev).name,
                    total_gb=round(total / (1024**3), 1),
                    used_gb=round(used / (1024**3), 1),
                    free_gb=round(free / (1024**3), 1),
                    used_pct=round(pct, 1),
                )
            )
            if len(partitions) >= 4:
                break

        return partitions

    def _collect_disk_io(self, now: float) -> DiskIoSnapshot:
        read_sectors = 0
        write_sectors = 0
        try:
            with open("/proc/diskstats", "r", encoding="utf-8") as fh:
                for line in fh:
                    parts = line.split()
                    if len(parts) < 10:
                        continue
                    name = parts[2]
                    # Count base block devices (sdX, nvmeXnY, vdX, mmcblkX) to avoid double-counting partitions
                    is_base = (
                        (name.startswith(("sd", "vd", "hd")) and name[-1].isalpha())
                        or (name.startswith("nvme") and "p" not in name)
                        or (name.startswith("mmcblk") and "p" not in name)
                    )
                    if not is_base:
                        continue
                    read_sectors += int(parts[5])
                    write_sectors += int(parts[9])
        except (OSError, ValueError):
            return DiskIoSnapshot()

        if self._prev_disk is None or now <= self._prev_disk_ts:
            self._prev_disk = (read_sectors, write_sectors)
            self._prev_disk_ts = now
            return DiskIoSnapshot()

        dt = now - self._prev_disk_ts
        d_read = max(0, read_sectors - self._prev_disk[0]) * 512 / 1024.0 / dt
        d_write = max(0, write_sectors - self._prev_disk[1]) * 512 / 1024.0 / dt
        self._prev_disk = (read_sectors, write_sectors)
        self._prev_disk_ts = now
        return DiskIoSnapshot(read_kbps=round(d_read, 1), write_kbps=round(d_write, 1))

    def _refresh_ipv4_cache(self, now: float) -> dict[str, str]:
        if now - self._ip_cache_ts < 15.0 and self._ip_cache:
            return self._ip_cache
        ips: dict[str, str] = {}
        try:
            out = subprocess.check_output(
                ["ip", "-4", "-o", "addr", "show"],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=2,
            )
            for line in out.splitlines():
                parts = line.split()
                if len(parts) >= 4:
                    iface = parts[1]
                    addr = parts[3].split("/", 1)[0]
                    if iface != "lo":
                        ips[iface] = addr
        except (OSError, subprocess.SubprocessError):
            pass
        self._ip_cache = ips
        self._ip_cache_ts = now
        return ips

    def _collect_network(self, now: float) -> list[NetInterface]:
        ips = self._refresh_ipv4_cache(now)
        raw: dict[str, tuple[int, int]] = {}
        try:
            with open("/proc/net/dev", "r", encoding="utf-8") as fh:
                for line in fh:
                    if ":" not in line:
                        continue
                    iface, rest = line.split(":", 1)
                    iface = iface.strip()
                    if iface == "lo":
                        continue
                    vals = rest.split()
                    if len(vals) >= 9:
                        raw[iface] = (int(vals[0]), int(vals[8]))
        except (OSError, ValueError):
            pass

        # Ensure physical interfaces in /sys/class/net appear even when in restricted namespaces
        try:
            for entry in sorted(os.listdir("/sys/class/net")):
                if entry != "lo" and entry not in raw:
                    raw[entry] = (0, 0)
        except OSError:
            pass

        dt = now - self._prev_net_ts if self._prev_net_ts > 0 and now > self._prev_net_ts else 0.0
        interfaces: list[NetInterface] = []
        for iface in sorted(raw.keys()):
            rx_b, tx_b = raw[iface]
            rx_kbps = tx_kbps = 0.0
            if dt > 0 and iface in self._prev_net:
                p_rx, p_tx = self._prev_net[iface]
                rx_kbps = max(0.0, (rx_b - p_rx) / 1024.0 / dt)
                tx_kbps = max(0.0, (tx_b - p_tx) / 1024.0 / dt)
            state_path = Path(f"/sys/class/net/{iface}/operstate")
            try:
                state = state_path.read_text(encoding="utf-8").strip().upper()
            except OSError:
                state = "UNKNOWN"
            interfaces.append(
                NetInterface(
                    name=iface,
                    state=state,
                    ipv4=ips.get(iface, "-"),
                    rx_kbps=round(rx_kbps, 1),
                    tx_kbps=round(tx_kbps, 1),
                    rx_total_mb=round(rx_b / (1024.0 * 1024.0), 1),
                    tx_total_mb=round(tx_b / (1024.0 * 1024.0), 1),
                )
            )

        self._prev_net = raw
        self._prev_net_ts = now
        return interfaces

    @staticmethod
    def _collect_thermals() -> list[ThermalSensor]:
        sensors: list[ThermalSensor] = []
        thermal_root = Path("/sys/class/thermal")
        if not thermal_root.exists():
            return sensors
        for zone in sorted(thermal_root.glob("thermal_zone*")):
            try:
                name = (zone / "type").read_text(encoding="utf-8").strip()
                raw_temp = int((zone / "temp").read_text(encoding="utf-8").strip())
                temp_c = raw_temp / 1000.0 if raw_temp > 200 else float(raw_temp)
                if -20.0 <= temp_c <= 130.0:
                    sensors.append(ThermalSensor(name=name, temp_c=round(temp_c, 1)))
            except (OSError, ValueError):
                continue
        return sensors

    @staticmethod
    def _collect_battery() -> BatterySnapshot:
        ps_root = Path("/sys/class/power_supply")
        if not ps_root.exists():
            return BatterySnapshot()

        bat_dir: Path | None = None
        ac_online: bool | None = None
        for entry in sorted(ps_root.iterdir()):
            name = entry.name
            if name.startswith("BAT") and bat_dir is None:
                bat_dir = entry
            elif name.startswith(("AC", "ADP")):
                try:
                    ac_online = (entry / "online").read_text(encoding="utf-8").strip() == "1"
                except OSError:
                    pass

        if bat_dir is None:
            return BatterySnapshot(present=False, ac_online=ac_online)

        try:
            cap = int((bat_dir / "capacity").read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            cap = 0
        try:
            status = (bat_dir / "status").read_text(encoding="utf-8").strip()
        except OSError:
            status = "Unknown"
        return BatterySnapshot(
            present=True,
            capacity_pct=cap,
            status=status,
            ac_online=ac_online,
        )

    @staticmethod
    def _collect_uptime() -> float:
        try:
            return float(Path("/proc/uptime").read_text(encoding="utf-8").split()[0])
        except (OSError, ValueError, IndexError):
            return 0.0

    def collect(self) -> dict[str, Any]:
        now = time.monotonic()
        cpu = self._collect_cpu()
        mem = self._collect_memory()
        disks = self._collect_disks()
        disk_io = self._collect_disk_io(now)
        net = self._collect_network(now)
        thermals = self._collect_thermals()
        battery = self._collect_battery()
        uptime_s = self._collect_uptime()

        primary_ip = next((n.ipv4 for n in net if n.ipv4 != "-"), "127.0.0.1")
        peak_temp = max((s.temp_c for s in thermals), default=None)

        return {
            "hostname": self._hostname,
            "os": self._os_pretty,
            "kernel": platform.release(),
            "uptime_seconds": int(uptime_s),
            "primary_ip": primary_ip,
            "cpu": cpu.__dict__,
            "memory": mem.__dict__,
            "disks": [d.__dict__ for d in disks],
            "disk_io": disk_io.__dict__,
            "network": [n.__dict__ for n in net],
            "thermals": [t.__dict__ for t in thermals],
            "peak_temp_c": peak_temp,
            "battery": battery.__dict__,
        }
