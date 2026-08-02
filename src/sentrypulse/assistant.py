# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

import json
import shutil
import urllib.error
import urllib.request

from .models import CheckResult, HealthSnapshot

PRIORITY_ORDER = ("critical", "warning", "attention", "unknown", "not_configured", "informational", "healthy")


def _priority(result: CheckResult) -> tuple[int, int]:
    try:
        index = PRIORITY_ORDER.index(result.status)
    except ValueError:
        index = len(PRIORITY_ORDER)
    return index, -result.severity


def rule_based_explanation(snapshot: HealthSnapshot) -> str:
    problem_results = [item for item in snapshot.results.values() if item.severity >= 2]
    notice_results = [item for item in snapshot.results.values() if item.severity == 1]
    problem_results.sort(key=_priority)
    notice_results.sort(key=_priority)
    lines = [f"System health is {snapshot.score}/100 and the overall state is {snapshot.overall_status}."]
    if not problem_results:
        lines.append("No core protection, backup, service, storage or thermal check currently requires urgent action.")
    else:
        lines.append(f"SentryPulse found {len(problem_results)} item{'s' if len(problem_results) != 1 else ''} that should be handled.")
        for index, item in enumerate(problem_results[:5], start=1):
            action = item.action_hint or "Open the matching tab and review its details"
            lines.append(f"{index}. {item.title}: {item.detail}. Next step: {action}.")
    if notice_results:
        lines.append(f"There are also {len(notice_results)} lower-priority notice{'s' if len(notice_results) != 1 else ''}, including {notice_results[0].title.lower()}.")
    lines.append("SentryPulse will not make privileged repairs without an explicit confirmation.")
    return "\n\n".join(lines)


def repair_plan(snapshot: HealthSnapshot) -> str:
    items = sorted((item for item in snapshot.results.values() if item.severity >= 1), key=_priority)
    if not items:
        return "No repair plan is needed. Run a fresh check after major updates or configuration changes."
    lines = ["Recommended order of work:"]
    for index, item in enumerate(items[:8], start=1):
        action = item.action_hint or f"Review {item.title}"
        lines.append(f"{index}. {action}. Current state: {item.value}. {item.detail}")
    lines.append("After each change, run the full health check again so the repair is verified rather than merely assumed.")
    return "\n".join(lines)


def ollama_available() -> bool:
    return shutil.which("ollama") is not None


def ask_ollama(
    snapshot: HealthSnapshot,
    question: str,
    model: str = "",
    *,
    include_optional_modules: bool = False,
    live_context: dict[str, object] | None = None,
    focus_context: dict[str, object] | None = None,
    timeout_seconds: float = 120.0,
    keep_alive: str = "5m",
    max_tokens: int | None = None,
) -> str:
    if not question.strip():
        return rule_based_explanation(snapshot)
    if not ollama_available():
        raise RuntimeError("Ollama is not installed. SentryPulse will use its rule-based assistant instead.")
    if not model:
        model = _first_ollama_model()
    if not model:
        raise RuntimeError("Ollama is installed, but no local model is available.")

    optional_keys = {
        "timeshift",
        "flatseal",
        "gamemode",
        "mangohud",
        "zram",
        "phone_integration",
        "syncthing",
        "opensnitch",
    }
    query = question.strip().lower()

    def include_result(item) -> bool:
        if include_optional_modules or item.key not in optional_keys or item.status != "not_configured":
            return True
        return item.key.replace("_", " ") in query or item.title.lower() in query

    concise_results = [
        {
            "key": item.key,
            "title": item.title,
            "status": item.status,
            "value": item.value,
            "detail": item.detail,
            "suggested_action": item.action_hint,
        }
        for item in snapshot.results.values()
        if include_result(item)
    ]
    system_prompt = (
        "You are the local explanatory assistant inside SentryPulse. "
        "Use only the diagnostic and live-monitor JSON supplied. Be concise, practical, and honest. "
        "Distinguish carefully between not installed, installed, configured, enabled, active, and disabled by preference. "
        "Detect first and recommend second. Do not use a generic package checklist. "
        "Do not describe an optional uninstalled provider as a problem unless the user specifically asks about it. "
        "Recommend improvements only when the supplied evidence supports a likely benefit, and label optional ideas clearly. "
        "Treat process CPU readings as short samples, not permanent facts. Use supplied session history to distinguish brief peaks from sustained activity. Do not invent process purpose from a name alone. "
        "For service questions, distinguish active state from boot enablement. "
        "Never claim that you executed a command. Never recommend removing kernels, deleting files, "
        "or disabling security without a backup and an explicit warning. Separate explanation from action."
    )
    context_payload: dict[str, object] = {"diagnostics": concise_results}
    if live_context:
        context_payload["live_monitor"] = live_context
    if focus_context:
        context_payload["selected_item"] = focus_context
    prompt = f"{system_prompt}\n\nSentryPulse context:\n{json.dumps(context_payload)}\n\nUser question: {question.strip()}"
    request_payload: dict[str, object] = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "keep_alive": keep_alive,
    }
    if max_tokens is not None and max_tokens > 0:
        request_payload["options"] = {"num_predict": int(max_tokens)}
    payload = json.dumps(request_payload).encode("utf-8")
    request = urllib.request.Request(
        "http://127.0.0.1:11434/api/generate",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=max(10.0, float(timeout_seconds))) as response:
            result = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        message = str(exc) or exc.__class__.__name__
        if "timed out" in message.lower() or isinstance(exc, TimeoutError):
            raise RuntimeError(f"Local assistant timed out after {float(timeout_seconds):g} seconds.") from exc
        raise RuntimeError(f"Local assistant request failed: {message}") from exc
    answer = str(result.get("response", "")).strip()
    if not answer:
        raise RuntimeError("The local model returned an empty response.")
    return answer



def rule_based_live_explanation(context: dict[str, object]) -> str:
    """Provide a cautious local explanation when Ollama is unavailable."""
    cpu = float(context.get("cpu_percent", 0.0) or 0.0)
    memory = context.get("memory", {}) if isinstance(context.get("memory"), dict) else {}
    used = float(memory.get("used_bytes", 0) or 0)
    total = float(memory.get("total_bytes", 0) or 0)
    memory_percent = used / total * 100.0 if total else 0.0
    temperature = context.get("temperature_c")
    gpu = context.get("gpu", {}) if isinstance(context.get("gpu"), dict) else {}
    history = context.get("session_history", {}) if isinstance(context.get("session_history"), dict) else {}
    processes = context.get("busiest_processes", []) if isinstance(context.get("busiest_processes"), list) else []
    lines = [f"Current CPU activity is {cpu:.1f}% and memory use is {memory_percent:.1f}%."]
    cpu_history = history.get("cpu_percent", {}) if isinstance(history.get("cpu_percent"), dict) else {}
    if cpu_history:
        lines.append(
            f"Across {int(float(cpu_history.get('samples', 0) or 0))} session samples, CPU averaged "
            f"{float(cpu_history.get('average', 0) or 0):.1f}% and peaked at {float(cpu_history.get('peak', 0) or 0):.1f}%."
        )
    if temperature is not None:
        lines.append(f"The highest readable temperature is {float(temperature):.1f} °C.")
    if gpu.get("available"):
        gpu_name = str(gpu.get("name", "GPU"))
        gpu_util = gpu.get("utilization_percent")
        gpu_temp = gpu.get("temperature_c")
        details = []
        if gpu_util is not None:
            details.append(f"{float(gpu_util):.1f}% utilization")
        if gpu_temp is not None:
            details.append(f"{float(gpu_temp):.1f} °C")
        lines.append(f"GPU telemetry for {gpu_name}: " + (", ".join(details) if details else "detected without live utilization counters") + ".")
    if processes:
        first = processes[0] if isinstance(processes[0], dict) else {}
        name = str(first.get("name", "unknown process"))
        process_cpu = float(first.get("cpu_percent", 0.0) or 0.0)
        lines.append(f"The busiest sampled process is {name} at {process_cpu:.1f}% CPU during this interval.")
    if cpu >= 90:
        lines.append("CPU activity is very high in this sample. Watch several refreshes before deciding it is sustained.")
    elif cpu >= 65:
        lines.append("CPU activity is elevated, but a short burst can be normal during updates, launches, or background work.")
    else:
        lines.append("Nothing in this single sample indicates sustained CPU pressure.")
    if memory_percent >= 90:
        lines.append("Memory pressure is high. Check swap activity and the largest processes before ending anything.")
    elif memory_percent >= 75:
        lines.append("Memory use is elevated but may still be normal if the system is caching data and swap remains quiet.")
    lines.append("Process control remains identity-checked, approval-gated, and separately audited.")
    return "\n\n".join(lines)


def fast_voice_command(
    question: str,
    *,
    live_context: dict[str, object] | None,
    snapshot: HealthSnapshot | None = None,
) -> str | None:
    """Answer common Sentinel voice commands without invoking an LLM.

    The router is deliberately narrow: it only handles requests that can be
    answered directly from current SentryPulse evidence. Ambiguous or open-ended
    questions return ``None`` and continue to the configured AI provider.
    """
    import re

    query = " ".join(question.lower().strip().split())
    if not query:
        return None

    context = live_context or {}
    memory = context.get("memory", {}) if isinstance(context.get("memory"), dict) else {}
    storage = context.get("root_storage", {}) if isinstance(context.get("root_storage"), dict) else {}
    network = context.get("network_bytes_per_second", {}) if isinstance(context.get("network_bytes_per_second"), dict) else {}
    gpu = context.get("gpu", {}) if isinstance(context.get("gpu"), dict) else {}
    processes = context.get("busiest_processes", []) if isinstance(context.get("busiest_processes"), list) else []

    def percent(used: object, total: object) -> float:
        try:
            used_f, total_f = float(used or 0), float(total or 0)
        except (TypeError, ValueError):
            return 0.0
        return used_f / total_f * 100.0 if total_f else 0.0

    def rate(value: object) -> str:
        try:
            amount = float(value or 0)
        except (TypeError, ValueError):
            amount = 0.0
        units = ("bytes", "kilobytes", "megabytes", "gigabytes")
        index = 0
        while amount >= 1024.0 and index < len(units) - 1:
            amount /= 1024.0
            index += 1
        return f"{amount:.1f} {units[index]} per second"

    cpu = float(context.get("cpu_percent", 0.0) or 0.0)
    memory_percent = percent(memory.get("used_bytes"), memory.get("total_bytes"))
    storage_percent = percent(storage.get("used_bytes"), storage.get("total_bytes"))
    temperature = context.get("temperature_c")

    briefing_phrases = (
        "brief me", "system briefing", "give me a briefing", "system status",
        "current status", "status report", "how is the system", "how's the system",
    )
    if any(phrase in query for phrase in briefing_phrases):
        busiest = ""
        if processes and isinstance(processes[0], dict):
            name = str(processes[0].get("name", "a process"))
            proc_cpu = float(processes[0].get("cpu_percent", 0.0) or 0.0)
            busiest = f" The busiest sampled process is {name} at {proc_cpu:.1f} percent CPU."
        temp_text = f" Highest temperature is {float(temperature):.1f} degrees Celsius." if temperature is not None else ""
        return (
            f"System briefing. CPU is {cpu:.1f} percent, memory is {memory_percent:.1f} percent, "
            f"and root storage is {storage_percent:.1f} percent used.{temp_text}{busiest}"
        )

    if re.search(r"\b(cpu|processor)\b", query) and any(word in query for word in ("usage", "use", "busy", "load", "percent", "status", "how")):
        return f"Current CPU usage is {cpu:.1f} percent."

    if re.search(r"\b(memory|ram)\b", query) and any(word in query for word in ("usage", "use", "used", "free", "percent", "status", "how")):
        return f"Current memory usage is {memory_percent:.1f} percent."

    if any(word in query for word in ("storage", "disk space", "drive space", "root disk")) and any(word in query for word in ("usage", "use", "used", "free", "percent", "status", "how", "space")):
        return f"Root storage is {storage_percent:.1f} percent used."

    if any(word in query for word in ("temperature", "temperatures", "thermal", "hot")):
        if temperature is None:
            return "No readable system temperature is available in the current telemetry sample."
        response = f"The highest readable system temperature is {float(temperature):.1f} degrees Celsius."
        gpu_temp = gpu.get("temperature_c") if gpu else None
        if gpu.get("available") and gpu_temp is not None:
            response += f" GPU temperature is {float(gpu_temp):.1f} degrees Celsius."
        return response

    if any(word in query for word in ("network", "download", "upload", "internet traffic")) and any(word in query for word in ("usage", "use", "speed", "traffic", "status", "how", "rate")):
        return f"Network receive rate is {rate(network.get('receive'))}, and send rate is {rate(network.get('send'))}."

    if any(phrase in query for phrase in ("busiest process", "top process", "using the most cpu", "highest cpu process")):
        if not processes or not isinstance(processes[0], dict):
            return "No process sample is available yet."
        item = processes[0]
        return f"The busiest sampled process is {item.get('name', 'unknown')} at {float(item.get('cpu_percent', 0.0) or 0.0):.1f} percent CPU."

    if any(phrase in query for phrase in ("failed service", "failed services", "service failures")) and snapshot is not None:
        failed = [
            item.title for item in snapshot.results.values()
            if item.status in {"critical", "warning"} and "service" in (item.title + " " + item.detail).lower()
        ]
        if failed:
            return "Failed service checks: " + ", ".join(failed[:5]) + "."
        return "No failed service check is present in the latest health snapshot."

    return None


def _first_ollama_model() -> str:
    import subprocess

    try:
        proc = subprocess.run(["ollama", "list"], capture_output=True, text=True, timeout=8, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    lines = [line.strip() for line in proc.stdout.splitlines()[1:] if line.strip()]
    return lines[0].split()[0] if lines else ""
