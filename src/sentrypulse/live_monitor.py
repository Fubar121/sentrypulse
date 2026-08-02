# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

import os
import pwd
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from .util import run_command


@dataclass(frozen=True, slots=True)
class ProcessSample:
    pid: int
    name: str
    user: str
    uid: int
    cpu_percent: float
    memory_bytes: int
    threads: int
    start_ticks: int
    command: str = ""
    executable: str = ""
    protected_reason: str = ""

    @property
    def is_current_user(self) -> bool:
        return self.uid == os.getuid()


@dataclass(frozen=True, slots=True)
class GPUStats:
    available: bool = False
    name: str = "No supported GPU telemetry"
    vendor: str = "unknown"
    utilization_percent: float | None = None
    memory_used: int | None = None
    memory_total: int | None = None
    temperature_c: float | None = None
    power_watts: float | None = None
    source: str = "unavailable"


@dataclass(slots=True)
class LiveSnapshot:
    sampled_at: float
    cpu_percent: float
    per_core_percent: list[float]
    load_average: tuple[float, float, float]
    memory_total: int
    memory_used: int
    memory_available: int
    swap_total: int
    swap_used: int
    root_total: int
    root_used: int
    root_free: int
    network_rx_rate: float
    network_tx_rate: float
    network_rx_total: int
    network_tx_total: int
    disk_read_rate: float
    disk_write_rate: float
    temperature_c: float | None
    temperature_label: str
    uptime_seconds: float
    gpu: GPUStats = field(default_factory=GPUStats)
    processes: list[ProcessSample] = field(default_factory=list)


class LiveMonitorCollector:
    """Collect lightweight Linux metrics directly from procfs and sysfs."""

    def __init__(self) -> None:
        self._last_time: float | None = None
        self._last_cpu: list[tuple[int, int]] = []
        self._last_network: tuple[int, int] | None = None
        self._last_disk: tuple[int, int] | None = None
        self._last_process_ticks: dict[int, int] = {}
        self._clock_ticks = max(1, int(os.sysconf("SC_CLK_TCK")))
        self._cpu_count = max(1, os.cpu_count() or 1)

    def sample(self) -> LiveSnapshot:
        now = time.monotonic()
        elapsed = max(0.001, now - self._last_time) if self._last_time is not None else 0.0

        cpu_rows = self._read_cpu_rows()
        cpu_percentages = self._cpu_percentages(cpu_rows)
        total_cpu = cpu_percentages[0] if cpu_percentages else 0.0
        per_core = cpu_percentages[1:] if len(cpu_percentages) > 1 else []

        mem = self._read_meminfo()
        memory_total = mem.get("MemTotal", 0)
        memory_available = mem.get("MemAvailable", mem.get("MemFree", 0))
        memory_used = max(0, memory_total - memory_available)
        swap_total = mem.get("SwapTotal", 0)
        swap_free = mem.get("SwapFree", 0)
        swap_used = max(0, swap_total - swap_free)

        root_total, root_used, root_free = shutil.disk_usage("/")

        network = self._read_network()
        if elapsed and self._last_network is not None:
            network_rx_rate = max(0.0, (network[0] - self._last_network[0]) / elapsed)
            network_tx_rate = max(0.0, (network[1] - self._last_network[1]) / elapsed)
        else:
            network_rx_rate = network_tx_rate = 0.0

        disk = self._read_disk_io()
        if elapsed and self._last_disk is not None:
            disk_read_rate = max(0.0, (disk[0] - self._last_disk[0]) / elapsed)
            disk_write_rate = max(0.0, (disk[1] - self._last_disk[1]) / elapsed)
        else:
            disk_read_rate = disk_write_rate = 0.0

        temperature_c, temperature_label = self._read_temperature()
        uptime_seconds = self._read_uptime()
        gpu = self._read_gpu()
        processes = self._read_processes(elapsed)

        self._last_time = now
        self._last_cpu = cpu_rows
        self._last_network = network
        self._last_disk = disk

        try:
            load_average = os.getloadavg()
        except OSError:
            load_average = (0.0, 0.0, 0.0)

        return LiveSnapshot(
            sampled_at=now,
            cpu_percent=total_cpu,
            per_core_percent=per_core,
            load_average=load_average,
            memory_total=memory_total,
            memory_used=memory_used,
            memory_available=memory_available,
            swap_total=swap_total,
            swap_used=swap_used,
            root_total=root_total,
            root_used=root_used,
            root_free=root_free,
            network_rx_rate=network_rx_rate,
            network_tx_rate=network_tx_rate,
            network_rx_total=network[0],
            network_tx_total=network[1],
            disk_read_rate=disk_read_rate,
            disk_write_rate=disk_write_rate,
            temperature_c=temperature_c,
            temperature_label=temperature_label,
            uptime_seconds=uptime_seconds,
            gpu=gpu,
            processes=processes,
        )

    @staticmethod
    def _read_cpu_rows() -> list[tuple[int, int]]:
        rows: list[tuple[int, int]] = []
        try:
            lines = Path("/proc/stat").read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return rows
        for line in lines:
            if not line.startswith("cpu"):
                break
            fields = line.split()
            if fields[0] != "cpu" and not fields[0][3:].isdigit():
                continue
            values = [int(value) for value in fields[1:]]
            total = sum(values)
            idle = (values[3] if len(values) > 3 else 0) + (values[4] if len(values) > 4 else 0)
            rows.append((total, idle))
        return rows

    def _cpu_percentages(self, rows: list[tuple[int, int]]) -> list[float]:
        if not self._last_cpu or len(self._last_cpu) != len(rows):
            return [0.0 for _ in rows]
        values: list[float] = []
        for current, previous in zip(rows, self._last_cpu):
            total_delta = current[0] - previous[0]
            idle_delta = current[1] - previous[1]
            busy_delta = max(0, total_delta - idle_delta)
            values.append(100.0 * busy_delta / total_delta if total_delta > 0 else 0.0)
        return values

    @staticmethod
    def _read_meminfo() -> dict[str, int]:
        values: dict[str, int] = {}
        try:
            lines = Path("/proc/meminfo").read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return values
        for line in lines:
            if ":" not in line:
                continue
            key, rest = line.split(":", 1)
            parts = rest.strip().split()
            if not parts:
                continue
            try:
                amount = int(parts[0])
            except ValueError:
                continue
            values[key] = amount * 1024 if len(parts) > 1 and parts[1].lower() == "kb" else amount
        return values

    @staticmethod
    def _read_network() -> tuple[int, int]:
        received = sent = 0
        try:
            lines = Path("/proc/net/dev").read_text(encoding="utf-8", errors="replace").splitlines()[2:]
        except OSError:
            return received, sent
        for line in lines:
            if ":" not in line:
                continue
            interface, rest = line.split(":", 1)
            if interface.strip() == "lo":
                continue
            fields = rest.split()
            if len(fields) >= 9:
                try:
                    received += int(fields[0])
                    sent += int(fields[8])
                except ValueError:
                    continue
        return received, sent

    @staticmethod
    def _read_disk_io() -> tuple[int, int]:
        sectors_read = sectors_written = 0
        try:
            lines = Path("/proc/diskstats").read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return 0, 0
        for line in lines:
            fields = line.split()
            if len(fields) < 14:
                continue
            name = fields[2]
            if name.startswith(("loop", "ram", "dm-")) or name[-1:].isdigit() and not name.startswith("nvme"):
                continue
            if name.startswith("nvme") and "p" in name:
                continue
            try:
                sectors_read += int(fields[5])
                sectors_written += int(fields[9])
            except ValueError:
                continue
        return sectors_read * 512, sectors_written * 512

    @staticmethod
    def _read_temperature() -> tuple[float | None, str]:
        candidates: list[tuple[float, str]] = []
        thermal_root = Path("/sys/class/thermal")
        for zone in thermal_root.glob("thermal_zone*"):
            try:
                raw = int((zone / "temp").read_text().strip())
                label = (zone / "type").read_text().strip() or zone.name
            except (OSError, ValueError):
                continue
            value = raw / 1000.0 if abs(raw) > 500 else float(raw)
            if -20.0 <= value <= 150.0:
                candidates.append((value, label))
        if not candidates:
            hwmon_root = Path("/sys/class/hwmon")
            for path in hwmon_root.glob("hwmon*/temp*_input"):
                try:
                    raw = int(path.read_text().strip())
                    value = raw / 1000.0 if abs(raw) > 500 else float(raw)
                    label_path = path.with_name(path.name.replace("_input", "_label"))
                    label = label_path.read_text().strip() if label_path.exists() else path.parent.name
                except (OSError, ValueError):
                    continue
                if -20.0 <= value <= 150.0:
                    candidates.append((value, label))
        if not candidates:
            return None, "No readable sensor"
        value, label = max(candidates, key=lambda item: item[0])
        return value, label

    @staticmethod
    def _read_gpu() -> GPUStats:
        """Collect GPU telemetry without requiring a vendor SDK."""
        if shutil.which("nvidia-smi"):
            command = [
                "nvidia-smi",
                "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw",
                "--format=csv,noheader,nounits",
            ]
            code, output = run_command(command, timeout=4)
            if code == 0 and output:
                line = output.splitlines()[0]
                fields = [part.strip() for part in line.split(",")]
                if len(fields) >= 6:
                    def number(value: str) -> float | None:
                        try:
                            return float(value)
                        except ValueError:
                            return None

                    used_mib = number(fields[2])
                    total_mib = number(fields[3])
                    return GPUStats(
                        available=True,
                        name=fields[0] or "NVIDIA GPU",
                        vendor="NVIDIA",
                        utilization_percent=number(fields[1]),
                        memory_used=int(used_mib * 1024 * 1024) if used_mib is not None else None,
                        memory_total=int(total_mib * 1024 * 1024) if total_mib is not None else None,
                        temperature_c=number(fields[4]),
                        power_watts=number(fields[5]),
                        source="nvidia-smi",
                    )

        vendor_names = {"0x1002": "AMD", "0x8086": "Intel", "0x10de": "NVIDIA"}
        drm_root = Path("/sys/class/drm")
        for card in sorted(drm_root.glob("card[0-9]*")):
            if not card.name[4:].isdigit():
                continue
            device = card / "device"
            if not device.exists():
                continue
            try:
                vendor_code = (device / "vendor").read_text().strip().lower()
            except OSError:
                vendor_code = ""
            vendor = vendor_names.get(vendor_code, vendor_code or "unknown")
            uevent = {}
            try:
                for line in (device / "uevent").read_text(encoding="utf-8", errors="replace").splitlines():
                    if "=" in line:
                        key, value = line.split("=", 1)
                        uevent[key] = value
            except OSError:
                pass
            name = uevent.get("DRIVER") or uevent.get("PCI_ID") or f"{vendor} GPU"

            def read_number(path: Path, divisor: float = 1.0) -> float | None:
                try:
                    return float(path.read_text().strip()) / divisor
                except (OSError, ValueError):
                    return None

            utilization = read_number(device / "gpu_busy_percent")
            memory_used = read_number(device / "mem_info_vram_used")
            memory_total = read_number(device / "mem_info_vram_total")
            temperature = None
            power = None
            for hwmon in device.glob("hwmon/hwmon*"):
                if temperature is None:
                    raw_temp = read_number(hwmon / "temp1_input")
                    if raw_temp is not None:
                        temperature = raw_temp / 1000.0 if abs(raw_temp) > 500 else raw_temp
                if power is None:
                    raw_power = read_number(hwmon / "power1_average")
                    if raw_power is not None:
                        power = raw_power / 1_000_000.0 if raw_power > 1000 else raw_power
            return GPUStats(
                available=True,
                name=name,
                vendor=vendor,
                utilization_percent=utilization,
                memory_used=int(memory_used) if memory_used is not None else None,
                memory_total=int(memory_total) if memory_total is not None else None,
                temperature_c=temperature,
                power_watts=power,
                source="sysfs",
            )
        return GPUStats()

    @staticmethod
    def _read_uptime() -> float:
        try:
            return float(Path("/proc/uptime").read_text().split()[0])
        except (OSError, ValueError, IndexError):
            return 0.0

    def _read_processes(self, elapsed: float, limit: int = 36) -> list[ProcessSample]:
        samples: list[ProcessSample] = []
        current_ticks: dict[int, int] = {}
        current_pid = os.getpid()
        try:
            entries = list(Path("/proc").iterdir())
        except OSError:
            return samples
        for entry in entries:
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            try:
                raw_stat = (entry / "stat").read_text(encoding="utf-8", errors="replace")
                close = raw_stat.rfind(")")
                if close < 0:
                    continue
                name_start = raw_stat.find("(")
                name = raw_stat[name_start + 1 : close] if name_start >= 0 else entry.name
                stat_fields = raw_stat[close + 2 :].split()
                status_lines = (entry / "status").read_text(encoding="utf-8", errors="replace").splitlines()
                uid = entry.stat().st_uid
            except (OSError, IndexError):
                continue
            if len(stat_fields) <= 19:
                continue
            try:
                ticks = int(stat_fields[11]) + int(stat_fields[12])
                threads = int(stat_fields[17])
                start_ticks = int(stat_fields[19])
            except (ValueError, IndexError):
                continue
            rss = 0
            for line in status_lines:
                if line.startswith("VmRSS:"):
                    parts = line.split()
                    try:
                        rss = int(parts[1]) * 1024
                    except (ValueError, IndexError):
                        pass
                    break
            previous = self._last_process_ticks.get(pid)
            cpu_percent = 0.0
            if elapsed and previous is not None:
                cpu_percent = max(0.0, (ticks - previous) / self._clock_ticks / elapsed * 100.0 / self._cpu_count)
            try:
                user = pwd.getpwuid(uid).pw_name
            except KeyError:
                user = str(uid)
            try:
                cmdline = (entry / "cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", errors="replace").strip()
            except OSError:
                cmdline = ""
            try:
                executable = os.readlink(entry / "exe")
            except OSError:
                executable = ""
            protected_reason = ""
            if pid == 1:
                protected_reason = "PID 1 is the system init process and is protected."
            elif pid == current_pid:
                protected_reason = "SentryPulse will not terminate its own process."
            current_ticks[pid] = ticks
            samples.append(
                ProcessSample(
                    pid=pid,
                    name=name,
                    user=user,
                    uid=uid,
                    cpu_percent=cpu_percent,
                    memory_bytes=rss,
                    threads=threads,
                    start_ticks=start_ticks,
                    command=cmdline,
                    executable=executable,
                    protected_reason=protected_reason,
                )
            )
        self._last_process_ticks = current_ticks
        samples.sort(key=lambda item: (item.cpu_percent, item.memory_bytes), reverse=True)
        return samples[:limit]


def format_bytes(value: float) -> str:
    value = max(0.0, float(value))
    units = ("B", "KiB", "MiB", "GiB", "TiB")
    index = 0
    while value >= 1024.0 and index < len(units) - 1:
        value /= 1024.0
        index += 1
    return f"{value:.0f} {units[index]}" if index == 0 else f"{value:.1f} {units[index]}"


def format_rate(value: float) -> str:
    return f"{format_bytes(value)}/s"


def format_uptime(seconds: float) -> str:
    total = max(0, int(seconds))
    days, remainder = divmod(total, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes = remainder // 60
    if days:
        return f"{days}d {hours}h {minutes}m"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def process_control_command(process: ProcessSample, signal_name: str) -> list[str] | None:
    """Build a narrow identity-checked process action command."""
    signal_name = signal_name.upper()
    if signal_name not in {"TERM", "KILL"} or process.pid <= 1 or process.protected_reason:
        return None
    helper = "/usr/lib/sentrypulse/sentrypulse-control-helper"
    command = [
        helper,
        "process",
        "--pid",
        str(process.pid),
        "--start-ticks",
        str(process.start_ticks),
        "--signal",
        signal_name,
    ]
    if process.uid != os.getuid():
        return ["pkexec", *command]
    return command


def live_snapshot_context(snapshot: LiveSnapshot, *, process_limit: int = 12) -> dict[str, object]:
    """Return a compact JSON-safe snapshot for local AI analysis."""
    return {
        "cpu_percent": round(snapshot.cpu_percent, 1),
        "per_core_percent": [round(value, 1) for value in snapshot.per_core_percent],
        "load_average": [round(value, 2) for value in snapshot.load_average],
        "memory": {
            "used_bytes": snapshot.memory_used,
            "total_bytes": snapshot.memory_total,
            "available_bytes": snapshot.memory_available,
        },
        "swap": {"used_bytes": snapshot.swap_used, "total_bytes": snapshot.swap_total},
        "root_storage": {
            "used_bytes": snapshot.root_used,
            "free_bytes": snapshot.root_free,
            "total_bytes": snapshot.root_total,
        },
        "network_bytes_per_second": {"receive": round(snapshot.network_rx_rate), "send": round(snapshot.network_tx_rate)},
        "disk_bytes_per_second": {"read": round(snapshot.disk_read_rate), "write": round(snapshot.disk_write_rate)},
        "temperature_c": round(snapshot.temperature_c, 1) if snapshot.temperature_c is not None else None,
        "temperature_label": snapshot.temperature_label,
        "gpu": {
            "available": snapshot.gpu.available,
            "name": snapshot.gpu.name,
            "vendor": snapshot.gpu.vendor,
            "utilization_percent": round(snapshot.gpu.utilization_percent, 1) if snapshot.gpu.utilization_percent is not None else None,
            "memory_used_bytes": snapshot.gpu.memory_used,
            "memory_total_bytes": snapshot.gpu.memory_total,
            "temperature_c": round(snapshot.gpu.temperature_c, 1) if snapshot.gpu.temperature_c is not None else None,
            "power_watts": round(snapshot.gpu.power_watts, 1) if snapshot.gpu.power_watts is not None else None,
            "source": snapshot.gpu.source,
        },
        "uptime_seconds": round(snapshot.uptime_seconds),
        "busiest_processes": [
            {
                "pid": item.pid,
                "name": item.name,
                "user": item.user,
                "cpu_percent": round(item.cpu_percent, 1),
                "memory_bytes": item.memory_bytes,
                "threads": item.threads,
                "command": item.command[:240],
            }
            for item in snapshot.processes[: max(1, process_limit)]
        ],
    }
