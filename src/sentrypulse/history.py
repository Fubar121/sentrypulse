# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

import csv
import io
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Iterable

from .live_monitor import LiveSnapshot, ProcessSample


@dataclass(frozen=True, slots=True)
class MetricPoint:
    sampled_at: float
    cpu_percent: float
    memory_percent: float
    disk_rate: float
    network_rate: float
    temperature_c: float | None
    gpu_percent: float | None
    gpu_temperature_c: float | None


class MetricHistory:
    """Bounded, in-memory Live Monitor history for the current app session."""

    VALID_KEYS = {
        "cpu_percent",
        "memory_percent",
        "disk_rate",
        "network_rate",
        "temperature_c",
        "gpu_percent",
        "gpu_temperature_c",
    }

    def __init__(self, max_points: int = 900) -> None:
        self._points: deque[MetricPoint] = deque(maxlen=max(30, int(max_points)))

    def add(self, snapshot: LiveSnapshot) -> MetricPoint:
        memory_percent = (
            snapshot.memory_used / snapshot.memory_total * 100.0 if snapshot.memory_total else 0.0
        )
        point = MetricPoint(
            sampled_at=snapshot.sampled_at,
            cpu_percent=max(0.0, snapshot.cpu_percent),
            memory_percent=max(0.0, memory_percent),
            disk_rate=max(0.0, snapshot.disk_read_rate + snapshot.disk_write_rate),
            network_rate=max(0.0, snapshot.network_rx_rate + snapshot.network_tx_rate),
            temperature_c=snapshot.temperature_c,
            gpu_percent=snapshot.gpu.utilization_percent if snapshot.gpu.available else None,
            gpu_temperature_c=snapshot.gpu.temperature_c if snapshot.gpu.available else None,
        )
        self._points.append(point)
        return point

    def clear(self) -> None:
        self._points.clear()

    def __len__(self) -> int:
        return len(self._points)

    def points(self, seconds: int | None = None) -> list[MetricPoint]:
        values = list(self._points)
        if not values or not seconds:
            return values
        cutoff = values[-1].sampled_at - max(1, seconds)
        return [point for point in values if point.sampled_at >= cutoff]

    def series(self, key: str, seconds: int | None = None) -> list[float]:
        if key not in self.VALID_KEYS:
            raise KeyError(key)
        values: list[float] = []
        for point in self.points(seconds):
            value = getattr(point, key)
            if value is not None:
                values.append(float(value))
        return values

    def summary(self, seconds: int | None = None) -> dict[str, dict[str, float]]:
        result: dict[str, dict[str, float]] = {}
        for key in self.VALID_KEYS:
            values = self.series(key, seconds)
            if not values:
                continue
            result[key] = {
                "current": round(values[-1], 2),
                "average": round(sum(values) / len(values), 2),
                "peak": round(max(values), 2),
                "samples": float(len(values)),
            }
        return result

    def to_csv(self) -> str:
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow([
            "sampled_monotonic_seconds",
            "cpu_percent",
            "memory_percent",
            "disk_bytes_per_second",
            "network_bytes_per_second",
            "temperature_c",
            "gpu_percent",
            "gpu_temperature_c",
        ])
        for point in self._points:
            writer.writerow([
                f"{point.sampled_at:.3f}",
                f"{point.cpu_percent:.2f}",
                f"{point.memory_percent:.2f}",
                f"{point.disk_rate:.2f}",
                f"{point.network_rate:.2f}",
                "" if point.temperature_c is None else f"{point.temperature_c:.2f}",
                "" if point.gpu_percent is None else f"{point.gpu_percent:.2f}",
                "" if point.gpu_temperature_c is None else f"{point.gpu_temperature_c:.2f}",
            ])
        return output.getvalue()


@dataclass(frozen=True, slots=True)
class ProcessHistorySummary:
    pid: int
    start_ticks: int
    name: str
    user: str
    samples: int
    current_cpu: float
    average_cpu: float
    peak_cpu: float
    current_memory: int
    peak_memory: int
    last_seen: float


class ProcessHistoryTracker:
    """Tracks sampled process activity by PID plus start time to avoid PID reuse."""

    def __init__(self, max_points: int = 180) -> None:
        self.max_points = max(10, int(max_points))
        self._samples: dict[tuple[int, int], deque[tuple[float, float, int]]] = defaultdict(
            lambda: deque(maxlen=self.max_points)
        )
        self._identity: dict[tuple[int, int], tuple[str, str]] = {}

    def update(self, processes: Iterable[ProcessSample], sampled_at: float) -> None:
        for process in processes:
            key = (process.pid, process.start_ticks)
            self._samples[key].append((sampled_at, max(0.0, process.cpu_percent), max(0, process.memory_bytes)))
            self._identity[key] = (process.name, process.user)

    def summary_for(self, process: ProcessSample) -> ProcessHistorySummary | None:
        return self._summary((process.pid, process.start_ticks))

    def summaries(self, limit: int = 30) -> list[ProcessHistorySummary]:
        summaries = [summary for key in self._samples if (summary := self._summary(key)) is not None]
        summaries.sort(key=lambda item: (item.peak_cpu, item.peak_memory), reverse=True)
        return summaries[: max(1, limit)]

    def clear(self) -> None:
        self._samples.clear()
        self._identity.clear()

    def _summary(self, key: tuple[int, int]) -> ProcessHistorySummary | None:
        samples = self._samples.get(key)
        if not samples:
            return None
        name, user = self._identity.get(key, (str(key[0]), "unknown"))
        cpu_values = [item[1] for item in samples]
        memory_values = [item[2] for item in samples]
        latest = samples[-1]
        return ProcessHistorySummary(
            pid=key[0],
            start_ticks=key[1],
            name=name,
            user=user,
            samples=len(samples),
            current_cpu=latest[1],
            average_cpu=sum(cpu_values) / len(cpu_values),
            peak_cpu=max(cpu_values),
            current_memory=latest[2],
            peak_memory=max(memory_values),
            last_seen=latest[0],
        )

    def to_csv(self) -> str:
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow([
            "pid",
            "start_ticks",
            "process",
            "user",
            "samples",
            "current_cpu_percent",
            "average_cpu_percent",
            "peak_cpu_percent",
            "current_memory_bytes",
            "peak_memory_bytes",
            "last_seen_monotonic_seconds",
        ])
        for item in self.summaries(limit=max(1, len(self._samples))):
            writer.writerow([
                item.pid,
                item.start_ticks,
                item.name,
                item.user,
                item.samples,
                f"{item.current_cpu:.2f}",
                f"{item.average_cpu:.2f}",
                f"{item.peak_cpu:.2f}",
                item.current_memory,
                item.peak_memory,
                f"{item.last_seen:.3f}",
            ])
        return output.getvalue()


@dataclass(frozen=True, slots=True)
class ThresholdEvent:
    key: str
    state: str
    title: str
    message: str


class ThresholdMonitor:
    """Requires sustained threshold crossings and reports only transitions."""

    def __init__(self, sustain_samples: int = 3) -> None:
        self.sustain_samples = max(1, int(sustain_samples))
        self._counts: dict[str, int] = defaultdict(int)
        self._active: set[str] = set()

    @property
    def active_keys(self) -> tuple[str, ...]:
        return tuple(sorted(self._active))

    def reset(self) -> None:
        self._counts.clear()
        self._active.clear()

    def evaluate(self, snapshot: LiveSnapshot, thresholds: dict[str, float]) -> list[ThresholdEvent]:
        memory_percent = snapshot.memory_used / snapshot.memory_total * 100.0 if snapshot.memory_total else 0.0
        disk_free_percent = snapshot.root_free / snapshot.root_total * 100.0 if snapshot.root_total else 100.0
        values: dict[str, tuple[float | None, float, bool, str, str]] = {
            "cpu": (snapshot.cpu_percent, thresholds.get("cpu_percent", 90.0), True, "CPU usage", "%"),
            "memory": (memory_percent, thresholds.get("memory_percent", 90.0), True, "Memory usage", "%"),
            "temperature": (snapshot.temperature_c, thresholds.get("temperature_c", 85.0), True, "System temperature", " °C"),
            "disk_free": (disk_free_percent, thresholds.get("disk_free_percent", 10.0), False, "Root free space", "%"),
            "gpu": (
                snapshot.gpu.utilization_percent if snapshot.gpu.available else None,
                thresholds.get("gpu_percent", 95.0),
                True,
                "GPU usage",
                "%",
            ),
            "gpu_temperature": (
                snapshot.gpu.temperature_c if snapshot.gpu.available else None,
                thresholds.get("gpu_temperature_c", 85.0),
                True,
                "GPU temperature",
                " °C",
            ),
        }
        events: list[ThresholdEvent] = []
        for key, (value, threshold, high_is_bad, title, unit) in values.items():
            if value is None:
                self._counts[key] = 0
                continue
            breached = value >= threshold if high_is_bad else value <= threshold
            if breached:
                self._counts[key] += 1
                if self._counts[key] >= self.sustain_samples and key not in self._active:
                    self._active.add(key)
                    direction = "above" if high_is_bad else "below"
                    events.append(ThresholdEvent(
                        key,
                        "triggered",
                        f"{title} alert",
                        f"{title} stayed {direction} the configured threshold: {value:.1f}{unit} versus {threshold:.1f}{unit}.",
                    ))
            else:
                self._counts[key] = 0
                if key in self._active:
                    recovery_margin = threshold * 0.95 if high_is_bad else threshold * 1.10
                    recovered = value < recovery_margin if high_is_bad else value > recovery_margin
                    if recovered:
                        self._active.remove(key)
                        events.append(ThresholdEvent(
                            key,
                            "recovered",
                            f"{title} recovered",
                            f"{title} returned to {value:.1f}{unit}.",
                        ))
        return events
