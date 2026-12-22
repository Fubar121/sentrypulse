# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

from concurrent.futures import Future

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from .ai_control import ProposedAction
from .assistant import (
    ask_ollama,
    live_snapshot_context,
    ollama_available,
    repair_plan,
    rule_based_explanation,
    rule_based_live_explanation,
)
from .policy import PERMISSION_LABELS, RISK_LABELS

LAUNCH_ACTIONS = {
    "backup.timeshift",
    "security.firewall",
    "security.flatseal",
    "security.lynis",
    "firmware.review",
    "devices.phone-integration",
    "devices.syncthing",
    "devices.opensnitch",
    "performance.easyeffects",
    "maintenance.updater",
    "maintenance.logs",
    "maintenance.cleanup",
}


class AIControlMixin:
    """Supervised AI Control, action planning, contextual recommendations and approvals."""

    def _set_assistant_response(self, text: str) -> None:
        self.assistant_response.get_buffer().set_text(text)

    def _ai_enabled(self) -> bool:
        return bool(self.settings.get("ai_enabled", True))

    def _ai_permission(self) -> str:
        return self.ai_policy.normalize_permission(str(self.settings.get("ai_permission_level", "recommend")))

    def _set_ai_permission(self, new_value: str) -> None:
        new_value = self.ai_policy.normalize_permission(new_value)
        old_value = self._ai_permission()
        if new_value != old_value:
            self.settings.set("ai_permission_level", new_value)
            self.ai_audit.record(
                "permission_changed",
                f"AI Control permission changed from {PERMISSION_LABELS[old_value]} to {PERMISSION_LABELS[new_value]}.",
                severity="warning" if new_value == "approved_execution" else "informational",
                metadata={"from": old_value, "to": new_value},
            )
        if hasattr(self, "ai_permission_button"):
            self.ai_permission_button.set_label(PERMISSION_LABELS[new_value])
            popover = self.ai_permission_button.get_popover()
            if popover is not None:
                popover.popdown()
        self._update_ai_control_status()
        self._render_ai_plan()
        self._refresh_ai_audit()

    def _update_ai_control_status(self, temporary: str = "") -> None:
        enabled = self._ai_enabled()
        permission = self._ai_permission()
        descriptions = {
            "locked": "Agent permission is locked. New questions, plans and approvals are blocked.",
            "observe": "Read-only explanations are enabled. Action planning and execution are blocked.",
            "recommend": "Explanations and registered action plans are enabled. Execution is blocked.",
            "approved_execution": "Registered actions may run only after an explicit per-step approval.",
        }
        detail = descriptions[permission] if enabled else "AI Control is switched off in Preferences. Diagnostics and manual SentryPulse actions remain available."
        if hasattr(self, "ai_permission_detail"):
            self.ai_permission_detail.set_label(detail)
        if hasattr(self, "ai_permission_button"):
            self.ai_permission_button.set_sensitive(enabled)
        for name in ("ai_ask_button", "ai_build_plan_button", "ai_explain_button", "ai_repair_button", "assistant_entry"):
            widget = getattr(self, name, None)
            if widget is not None:
                widget.set_sensitive(enabled)
        if not hasattr(self, "assistant_status"):
            return
        if not enabled:
            prefix = "AI Control off • local diagnostics remain active."
        else:
            provider = "Ollama available locally" if ollama_available() else "Rule-based local engine active"
            evidence = "live evidence enabled" if self.settings.get("ai_include_live_monitor", True) else "health snapshot only"
            prefix = f"{PERMISSION_LABELS[permission]} • {provider} • {evidence}."
        self.assistant_status.set_label(f"{temporary} {prefix}".strip() if temporary else prefix)

    def _kill_agent(self) -> None:
        old_value = self._ai_permission()
        self._set_ai_permission("locked")
        self.ai_plan = []
        self._render_ai_plan()
        self._set_assistant_response(
            "AI Control is locked. New AI questions, plans and approvals are blocked. "
            "Tasks already handed to the operating system may continue until they finish or are stopped through normal system tools."
        )
        self.ai_audit.record(
            "kill_agent",
            "Kill Agent was activated; future AI approvals were locked and the displayed plan was cleared.",
            severity="warning",
            metadata={"previous_permission": old_value},
        )
        self._update_ai_control_status("Kill Agent activated.")
        self._refresh_ai_audit()
        self._add_notification("warning", "AI Control locked", "Kill Agent blocked new AI plans and approvals.", route="assistant", banner=True)

    def _build_ai_plan(self) -> None:
        if not self._ai_enabled():
            message = "AI Control is switched off in Preferences. Turn it on before building an action plan."
            self._set_assistant_response(message)
            self.ai_audit.record("plan_blocked", message, severity="warning", metadata={"enabled": False})
            self._refresh_ai_audit()
            return
        permission = self._ai_permission()
        decision = self.ai_policy.can_recommend(permission)
        if not decision.allowed:
            self._set_assistant_response(decision.reason)
            self.ai_audit.record("plan_blocked", decision.reason, severity="warning", metadata={"permission": permission})
            self._refresh_ai_audit()
            return
        if not self.current_snapshot:
            self._set_assistant_response("The health check is still running. Build the plan after diagnostics finish.")
            return
        question = self.assistant_entry.get_text().strip()
        self.ai_plan = self.ai_engine.build_plan(
            self.current_snapshot,
            question,
            allow_install_recommendations=bool(self.settings.get("ai_allow_install_recommendations", True)),
        )
        self._set_assistant_response(self.ai_engine.summary(self.ai_plan))
        self.ai_audit.record(
            "plan_generated",
            f"Prepared {len(self.ai_plan)} registered action proposal(s); nothing was executed.",
            metadata={"count": len(self.ai_plan), "permission": permission, "health_score": self.current_snapshot.score},
        )
        self._render_ai_plan()
        self._refresh_ai_audit()

    def _render_ai_plan(self) -> None:
        if not hasattr(self, "ai_plan_box"):
            return
        while child := self.ai_plan_box.get_first_child():
            self.ai_plan_box.remove(child)
        if not self.ai_plan:
            empty = Gtk.Label(
                label="No action plan is loaded. Enter a request in Control or rebuild from the current health snapshot.",
                xalign=0,
            )
            empty.set_wrap(True)
            empty.add_css_class("empty-plan")
            self.ai_plan_box.append(empty)
            return

        can_run = self._ai_enabled() and self._ai_permission() == "approved_execution"
        for index, proposal in enumerate(self.ai_plan, start=1):
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=9)
            card.add_css_class("ai-plan-card")

            header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            number = Gtk.Label(label=str(index))
            number.add_css_class("ai-step-number")
            header.append(number)
            title = Gtk.Label(label=proposal.label, xalign=0)
            title.set_hexpand(True)
            title.add_css_class("card-title")
            header.append(title)
            risk = Gtk.Label(label=RISK_LABELS.get(proposal.risk, proposal.risk.title()))
            risk.add_css_class("risk-badge")
            risk.add_css_class(f"risk-{proposal.risk}")
            header.append(risk)
            card.append(header)

            reason = Gtk.Label(label=proposal.reason, xalign=0)
            reason.set_wrap(True)
            reason.add_css_class("card-detail")
            card.append(reason)

            details = Gtk.Label(
                label=(
                    f"Affected: {proposal.affected_area}\n"
                    f"Rollback: {proposal.rollback_hint}\n"
                    f"Authorization: {'Required' if proposal.privileged else 'Not normally required'}"
                ),
                xalign=0,
            )
            details.set_wrap(True)
            details.add_css_class("section-detail")
            card.append(details)

            command_label = Gtk.Label(
                label=f"Command preview\n{proposal.command_preview}",
                xalign=0,
            )
            command_label.set_wrap(True)
            command_label.set_selectable(True)
            command_label.add_css_class("command-preview")
            card.append(command_label)

            buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            approve = Gtk.Button(label="Approve & run", icon_name="media-playback-start-symbolic")
            approve.add_css_class("suggested-action")
            approve.set_sensitive(can_run and proposal.available)
            if not can_run:
                approve.set_tooltip_text("Switch Agent permission to Approved Execution first.")
            elif not proposal.available:
                approve.set_tooltip_text("The required command or application is not currently available.")
            approve.connect("clicked", lambda _button, item=proposal: self._approve_ai_action(item))
            buttons.append(approve)
            reject = Gtk.Button(label="Reject", icon_name="window-close-symbolic")
            reject.connect("clicked", lambda _button, item=proposal: self._reject_ai_action(item))
            buttons.append(reject)
            if proposal.route:
                open_section = Gtk.Button(label="Open section", icon_name="go-next-symbolic")
                open_section.connect("clicked", lambda _button, route=proposal.route: self._open_route(route))
                buttons.append(open_section)
            card.append(buttons)
            self.ai_plan_box.append(card)

    def _approve_ai_action(self, proposal: ProposedAction) -> None:
        if not self._ai_enabled():
            self._add_notification("warning", "AI action blocked", "AI Control is switched off in Preferences.", route="assistant", banner=True)
            return
        spec = self.actions.get(proposal.action_id)
        if not spec:
            self._add_notification("critical", "AI proposal rejected", "The registered action no longer exists.", route="assistant")
            return
        decision = self.ai_policy.can_execute(self._ai_permission(), spec, self.actions)
        if not decision.allowed:
            self.ai_audit.record(
                "approval_blocked",
                decision.reason,
                severity="warning",
                action_id=proposal.action_id,
                metadata={"proposal_id": proposal.proposal_id},
            )
            self._refresh_ai_audit()
            self._add_notification("warning", "AI action blocked", decision.reason, route="assistant", banner=True)
            self._render_ai_plan()
            return

        body = (
            f"Reason: {proposal.reason}\n\n"
            f"Risk: {RISK_LABELS.get(proposal.risk, proposal.risk.title())}\n"
            f"Affected: {proposal.affected_area}\n"
            f"Authorization: {'Required' if proposal.privileged else 'Not normally required'}\n\n"
            f"Exact command:\n{proposal.command_preview}\n\n"
            f"Rollback guidance: {proposal.rollback_hint}"
        )
        dialog = Adw.MessageDialog.new(self, f"Approve AI-proposed step: {proposal.label}?", body)
        dialog.add_response("cancel", "Reject")
        dialog.add_response("approve", "Approve & run")
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.set_response_appearance(
            "approve",
            Adw.ResponseAppearance.DESTRUCTIVE if proposal.risk == "high" else Adw.ResponseAppearance.SUGGESTED,
        )
        dialog.connect("response", lambda _dialog, response, item=proposal: self._ai_approval_response(item, response))
        dialog.present()

    def _ai_approval_response(self, proposal: ProposedAction, response: str) -> None:
        if not self._ai_enabled():
            self.ai_audit.record("approval_blocked", "AI Control was switched off before execution.", severity="warning", action_id=proposal.action_id)
            self._refresh_ai_audit()
            return
        if response != "approve":
            self.ai_audit.record(
                "proposal_rejected",
                f"Rejected proposal: {proposal.label}.",
                action_id=proposal.action_id,
                metadata={"proposal_id": proposal.proposal_id, "risk": proposal.risk},
            )
            self._refresh_ai_audit()
            return
        spec = self.actions.get(proposal.action_id)
        if not spec:
            return
        decision = self.ai_policy.can_execute(self._ai_permission(), spec, self.actions)
        if not decision.allowed:
            self.ai_audit.record("approval_blocked", decision.reason, severity="warning", action_id=proposal.action_id)
            self._add_notification("warning", "AI action blocked", decision.reason, route="assistant", banner=True)
            self._refresh_ai_audit()
            return
        self.ai_audit.record(
            "proposal_approved",
            f"Approved registered action: {proposal.label}.",
            severity="warning" if proposal.risk == "high" else "informational",
            action_id=proposal.action_id,
            metadata={"proposal_id": proposal.proposal_id, "risk": proposal.risk},
        )
        self._refresh_ai_audit()
        self._execute_action(spec, ai_proposal=proposal)

    def _reject_ai_action(self, proposal: ProposedAction) -> None:
        self.ai_plan = [item for item in self.ai_plan if item.proposal_id != proposal.proposal_id]
        self.ai_audit.record(
            "proposal_rejected",
            f"Rejected proposal: {proposal.label}.",
            action_id=proposal.action_id,
            metadata={"proposal_id": proposal.proposal_id, "risk": proposal.risk},
        )
        self._render_ai_plan()
        self._refresh_ai_audit()

    def _refresh_ai_audit(self) -> bool:
        if hasattr(self, "ai_audit_view"):
            self.ai_audit_view.get_buffer().set_text(self.ai_audit.render_text())
        return False

    def _ask_assistant(self) -> None:
        if not self._ai_enabled():
            message = "AI Control is switched off in Preferences. Turn it on before asking the local assistant."
            self._set_assistant_response(message)
            self.ai_audit.record("question_blocked", message, severity="warning", metadata={"enabled": False})
            self._refresh_ai_audit()
            return
        permission = self._ai_permission()
        if permission == "locked":
            message = "AI Control is locked. Change Agent permission before asking for an explanation."
            self._set_assistant_response(message)
            self.ai_audit.record("question_blocked", message, severity="warning", metadata={"permission": permission})
            self._refresh_ai_audit()
            return
        if not self.current_snapshot:
            self._set_assistant_response("The health check is still running. Try again after the dashboard finishes collecting diagnostics.")
            return
        question = self.assistant_entry.get_text().strip()
        self.ai_last_question = question
        provider = str(self.settings.get("assistant_provider", "auto"))
        model = str(self.settings.get("assistant_model", ""))
        use_ollama = provider == "ollama" or (provider == "auto" and ollama_available())
        include_live = bool(self.settings.get("ai_include_live_monitor", True)) and self.live_snapshot is not None
        live_context = live_snapshot_context(self.live_snapshot) if include_live and self.live_snapshot else None
        if live_context is not None and len(self.metric_history):
            live_context["session_history"] = self.metric_history.summary(self.history_range_seconds)
            live_context["active_threshold_alerts"] = list(self.threshold_monitor.active_keys)
        focus_context = self.ai_focus_context
        self.ai_focus_context = None
        self.ai_force_live_context = False
        self._update_ai_control_status("Thinking locally with live evidence…" if use_ollama and live_context else ("Thinking locally…" if use_ollama else "Building a rule-based explanation…"))
        self.ai_audit.record(
            "question_received",
            "A local diagnostic question was submitted; question text was not written to the audit trail.",
            metadata={
                "provider": "ollama" if use_ollama else "rules",
                "permission": permission,
                "live_context": bool(live_context),
                "selected_type": str(focus_context.get("type", "")) if focus_context else "",
            },
        )
        self._task_started("AI Control")

        def worker() -> str:
            if use_ollama:
                try:
                    return ask_ollama(
                        self.current_snapshot,
                        question or "Explain the current health snapshot and prioritize the next actions.",
                        model,
                        include_optional_modules=bool(self.settings.get("ai_include_optional_modules", False)),
                        live_context=live_context,
                        focus_context=focus_context,
                    )
                except RuntimeError as exc:
                    fallback = rule_based_live_explanation(live_context) if live_context else rule_based_explanation(self.current_snapshot)
                    return f"Local model unavailable: {exc}\n\n{fallback}"
            if live_context and any(term in question.lower() for term in ("cpu", "memory", "process", "temperature", "network", "disk", "activity", "service")):
                return rule_based_live_explanation(live_context)
            if "plan" in question.lower() or "first" in question.lower() or "fix" in question.lower():
                return repair_plan(self.current_snapshot)
            return rule_based_explanation(self.current_snapshot)

        future = self.executor.submit(worker)
        future.add_done_callback(lambda done: GLib.idle_add(self._assistant_finished, done))

    def _assistant_finished(self, future: Future) -> bool:
        self._task_ended()
        try:
            answer = future.result()
        except Exception as exc:
            answer = f"AI Control error: {exc}"
            self.ai_audit.record("answer_failed", str(exc), severity="critical")
        else:
            self.ai_audit.record("answer_generated", "A local explanation was generated; no privileged action was taken.")
        self._set_assistant_response(answer)
        self._render_ai_recommendations(self.ai_last_question, answer)
        self._update_ai_control_status("Answer generated locally. No privileged action was taken.")
        self._refresh_ai_audit()
        return False

    def _render_ai_recommendations(self, question: str, answer: str) -> None:
        if not hasattr(self, "ai_recommendation_box"):
            return
        while child := self.ai_recommendation_box.get_first_child():
            self.ai_recommendation_box.remove(child)
        if not self.current_snapshot:
            return
        allow_installs = bool(self.settings.get("ai_allow_install_recommendations", True))
        proposals = self.ai_engine.build_plan(
            self.current_snapshot,
            question,
            limit=4,
            allow_install_recommendations=allow_installs,
        )
        seen = {item.action_id for item in proposals}
        answer_lower = answer.lower()
        actionable_states = {"not_configured", "attention", "warning", "critical", "unknown"}
        for result in self.current_snapshot.results.values():
            if len(proposals) >= 4 or result.status not in actionable_states:
                continue
            names = {result.key.replace("_", " ").lower(), result.title.lower()}
            if not any(name and name in answer_lower for name in names):
                continue
            for item in self.ai_engine.build_plan(
                self.current_snapshot,
                result.title,
                limit=2,
                allow_install_recommendations=allow_installs,
            ):
                if item.action_id not in seen:
                    proposals.append(item)
                    seen.add(item.action_id)
                    if len(proposals) >= 4:
                        break
        proposals = [item for item in proposals if item.action_id not in self.ai_ignored_actions]
        self.ai_recommendations = proposals
        if not proposals:
            empty = Gtk.Label(label="No matching registered action is needed for this answer.", xalign=0)
            empty.add_css_class("empty-plan")
            self.ai_recommendation_box.append(empty)
            return
        for proposal in proposals:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            row.add_css_class("ai-recommendation-row")
            icon_name = self.actions[proposal.action_id].icon
            row.append(Gtk.Image.new_from_icon_name(icon_name))
            text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            text.set_hexpand(True)
            title = Gtk.Label(label=proposal.label, xalign=0)
            title.add_css_class("card-title")
            text.append(title)
            detail = Gtk.Label(label=proposal.reason, xalign=0)
            detail.set_wrap(True)
            detail.set_lines(2)
            detail.add_css_class("section-detail")
            text.append(detail)
            row.append(text)

            primary_label = "Install" if proposal.action_id.startswith("install.") else (
                "Open" if self.actions[proposal.action_id].kind == "route" or proposal.action_id in LAUNCH_ACTIONS else "Review"
            )
            primary = Gtk.Button(label=primary_label)
            primary.add_css_class("suggested-action")
            primary.connect("clicked", lambda _button, item=proposal: self._use_ai_recommendation(item))
            row.append(primary)
            if proposal.route:
                open_section = Gtk.Button(label="Open section")
                open_section.connect("clicked", lambda _button, route=proposal.route: self._open_route(route))
                row.append(open_section)
            ignore = Gtk.Button(label="Ignore", icon_name="window-close-symbolic")
            ignore.add_css_class("flat")
            ignore.connect("clicked", lambda _button, item=proposal: self._ignore_ai_recommendation(item))
            row.append(ignore)
            self.ai_recommendation_box.append(row)

    def _build_contextual_ai_plan(self) -> None:
        if not self.ai_recommendations:
            self._build_ai_plan()
            return
        permission = self._ai_permission()
        decision = self.ai_policy.can_recommend(permission)
        if not decision.allowed:
            self._set_assistant_response(decision.reason)
            return
        self.ai_plan = list(self.ai_recommendations)
        self._set_assistant_response(self.ai_engine.summary(self.ai_plan))
        self._render_ai_plan()
        if hasattr(self, "ai_substack"):
            self.ai_substack.set_visible_child_name("plan")
        self.ai_audit.record(
            "contextual_plan_generated",
            f"Prepared {len(self.ai_plan)} action(s) from visible AI recommendations; nothing was executed.",
            metadata={"count": len(self.ai_plan), "permission": permission},
        )
        self._refresh_ai_audit()

    def _use_ai_recommendation(self, proposal: ProposedAction) -> None:
        spec = self.actions[proposal.action_id]
        if spec.kind == "route":
            self._open_route(spec.route)
            return
        self.ai_plan = [proposal]
        self._render_ai_plan()
        if self._ai_permission() == "approved_execution":
            self._approve_ai_action(proposal)
            return
        if hasattr(self, "ai_substack"):
            self.ai_substack.set_visible_child_name("plan")
        self._add_notification(
            "informational",
            f"{proposal.label} added to the action plan",
            "Review the command, switch to Approved Execution, and approve the step when ready.",
            route="assistant",
            banner=True,
        )

    def _reset_ignored_recommendations(self) -> None:
        self.ai_ignored_actions.clear()
        self.settings.set("ai_ignored_actions", [])
        self._add_notification("healthy", "AI suggestions reset", "Previously ignored registered recommendations may appear again.", route="assistant")
        if hasattr(self, "ai_recommendation_box"):
            buffer = self.assistant_response.get_buffer()
            answer = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)
            self._render_ai_recommendations(self.ai_last_question, answer)

    def _ignore_ai_recommendation(self, proposal: ProposedAction) -> None:
        self.ai_ignored_actions.add(proposal.action_id)
        self.settings.set("ai_ignored_actions", sorted(self.ai_ignored_actions))
        self.ai_audit.record(
            "recommendation_ignored",
            f"Ignored contextual recommendation: {proposal.label}.",
            action_id=proposal.action_id,
        )
        self._render_ai_recommendations(self.ai_last_question, self.assistant_response.get_buffer().get_text(
            self.assistant_response.get_buffer().get_start_iter(),
            self.assistant_response.get_buffer().get_end_iter(),
            False,
        ))
        self._refresh_ai_audit()

