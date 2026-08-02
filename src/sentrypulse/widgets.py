# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # noqa: E402

from .models import CheckResult, NotificationItem
from .notifications import NotificationStore

STATUS_CLASSES = ("healthy", "informational", "attention", "warning", "critical", "unknown", "not-configured")


class StatusCard(Gtk.Box):
    def __init__(self, icon_name: str, title: str, result_key: str) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.result_key = result_key
        self.add_css_class("status-card")
        self.set_hexpand(True)

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        icon = Gtk.Image.new_from_icon_name(icon_name)
        icon.add_css_class("card-icon")
        top.append(icon)

        title_label = Gtk.Label(label=title, xalign=0)
        title_label.add_css_class("card-title")
        title_label.set_hexpand(True)
        top.append(title_label)

        self.badge = Gtk.Label(label="Checking")
        self.badge.add_css_class("status-badge")
        self.badge.add_css_class("unknown")
        top.append(self.badge)
        self.append(top)

        self.value = Gtk.Label(label="…", xalign=0)
        self.value.add_css_class("card-value")
        self.value.set_wrap(True)
        self.append(self.value)

        self.detail = Gtk.Label(label="Collecting system status", xalign=0)
        self.detail.add_css_class("card-detail")
        self.detail.set_wrap(True)
        self.detail.set_lines(3)
        self.append(self.detail)

        self.hint = Gtk.Label(label="", xalign=0)
        self.hint.add_css_class("card-hint")
        self.hint.set_wrap(True)
        self.hint.set_visible(False)
        self.append(self.hint)

    def update_result(self, result: CheckResult) -> None:
        for name in STATUS_CLASSES:
            self.badge.remove_css_class(name)
        css_name = result.status.replace("_", "-")
        self.badge.add_css_class(css_name)
        badge_text = {
            "healthy": "Healthy",
            "informational": "Info",
            "attention": "Attention",
            "warning": "Warning",
            "critical": "Critical",
            "unknown": "Unknown",
            "not_configured": "Optional",
        }.get(result.status, result.status.title())
        self.badge.set_label(badge_text)
        self.value.set_label(result.value)
        self.detail.set_label(result.detail)
        self.hint.set_label(result.action_hint)
        self.hint.set_visible(bool(result.action_hint))


class InlineBanner(Gtk.Revealer):
    def __init__(self, on_open: Callable[[str], None]) -> None:
        super().__init__()
        self.on_open = on_open
        self.route = ""
        self.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        self.set_transition_duration(180)

        self.box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.box.add_css_class("inline-banner")
        self.icon = Gtk.Image.new_from_icon_name("dialog-information-symbolic")
        self.icon.set_pixel_size(24)
        self.box.append(self.icon)

        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text.set_hexpand(True)
        self.title = Gtk.Label(label="", xalign=0)
        self.title.add_css_class("banner-title")
        text.append(self.title)
        self.message = Gtk.Label(label="", xalign=0)
        self.message.add_css_class("banner-message")
        self.message.set_wrap(True)
        text.append(self.message)
        self.box.append(text)

        self.open_button = Gtk.Button(label="Review")
        self.open_button.add_css_class("suggested-action")
        self.open_button.connect("clicked", self._open)
        self.box.append(self.open_button)
        close = Gtk.Button(icon_name="window-close-symbolic")
        close.add_css_class("flat")
        close.set_tooltip_text("Dismiss banner")
        close.connect("clicked", lambda _button: self.set_reveal_child(False))
        self.box.append(close)
        self.set_child(self.box)

    def show_message(self, severity: str, title: str, message: str, route: str = "") -> None:
        for name in STATUS_CLASSES:
            self.box.remove_css_class(name)
        self.box.add_css_class(severity.replace("_", "-"))
        icon = {
            "healthy": "emblem-default-symbolic",
            "informational": "dialog-information-symbolic",
            "attention": "dialog-information-symbolic",
            "warning": "dialog-warning-symbolic",
            "critical": "dialog-error-symbolic",
        }.get(severity, "dialog-information-symbolic")
        self.icon.set_from_icon_name(icon)
        self.title.set_label(title)
        self.message.set_label(message)
        self.route = route
        self.open_button.set_visible(bool(route))
        self.set_reveal_child(True)

    def _open(self, _button: Gtk.Button) -> None:
        if self.route:
            self.on_open(self.route)
        self.set_reveal_child(False)


class NotificationPopover(Gtk.Popover):
    def __init__(
        self,
        store: NotificationStore,
        on_changed: Callable[[], None],
        on_route: Callable[[str], None],
    ) -> None:
        super().__init__()
        self.store = store
        self.on_changed = on_changed
        self.on_route = on_route
        self.set_size_request(440, 520)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        outer.add_css_class("notification-panel")
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.set_margin_top(14)
        header.set_margin_bottom(10)
        header.set_margin_start(14)
        header.set_margin_end(14)
        title = Gtk.Label(label="Notification centre", xalign=0)
        title.add_css_class("panel-title")
        title.set_hexpand(True)
        header.append(title)

        mark = Gtk.Button(label="Read all")
        mark.add_css_class("flat")
        mark.connect("clicked", self._mark_all_read)
        header.append(mark)
        clear = Gtk.MenuButton(icon_name="view-more-symbolic")
        clear.set_tooltip_text("Notification options")
        menu = Gtk.Popover()
        menu_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        menu_box.set_margin_top(8)
        menu_box.set_margin_bottom(8)
        menu_box.set_margin_start(8)
        menu_box.set_margin_end(8)
        clear_read = Gtk.Button(label="Clear read notifications")
        clear_read.add_css_class("flat")
        clear_read.connect("clicked", self._clear_read)
        menu_box.append(clear_read)
        clear_all = Gtk.Button(label="Clear all notifications")
        clear_all.add_css_class("flat")
        clear_all.connect("clicked", self._clear_all)
        menu_box.append(clear_all)
        menu.set_child(menu_box)
        clear.set_popover(menu)
        header.append(clear)
        outer.append(header)
        outer.append(Gtk.Separator())

        self.listbox = Gtk.ListBox()
        self.listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        self.listbox.add_css_class("notification-list")
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_vexpand(True)
        scroll.set_child(self.listbox)
        outer.append(scroll)
        self.set_child(outer)
        self.refresh()

    def _mark_all_read(self, _button: Gtk.Button) -> None:
        self.store.mark_all_read()
        self.on_changed()

    def _clear_read(self, _button: Gtk.Button) -> None:
        self.store.clear_read()
        self.on_changed()

    def _clear_all(self, _button: Gtk.Button) -> None:
        self.store.clear_all()
        self.on_changed()

    def _open_item(self, _button: Gtk.Button, item: NotificationItem) -> None:
        self.store.mark_read(item.id)
        self.on_changed()
        if item.route:
            self.popdown()
            self.on_route(item.route)

    def refresh(self) -> None:
        while child := self.listbox.get_first_child():
            self.listbox.remove(child)
        if not self.store.items:
            empty = Gtk.Label(label="No notifications yet")
            empty.add_css_class("empty-state")
            empty.set_margin_top(50)
            empty.set_margin_bottom(50)
            self.listbox.append(empty)
            return
        for item in self.store.items[:50]:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            row.set_margin_top(11)
            row.set_margin_bottom(11)
            row.set_margin_start(14)
            row.set_margin_end(14)
            dot = Gtk.Label(label="●")
            dot.add_css_class("notification-dot")
            dot.add_css_class(item.severity.replace("_", "-"))
            row.append(dot)
            text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            text.set_hexpand(True)
            title = Gtk.Label(label=item.title, xalign=0)
            title.add_css_class("notification-title")
            if item.unread:
                title.add_css_class("unread")
            text.append(title)
            body = Gtk.Label(label=item.message, xalign=0)
            body.set_wrap(True)
            body.set_lines(3)
            body.add_css_class("notification-body")
            text.append(body)
            stamp = Gtk.Label(label=f"{item.source.title()} • {item.timestamp.replace('T', ' ')}", xalign=0)
            stamp.add_css_class("notification-time")
            text.append(stamp)
            row.append(text)
            if item.route:
                open_button = Gtk.Button(icon_name="go-next-symbolic")
                open_button.add_css_class("flat")
                open_button.set_tooltip_text("Open related section")
                open_button.connect("clicked", self._open_item, item)
                row.append(open_button)
            self.listbox.append(row)


class HistoryChart(Gtk.Box):
    """Compact GTK4 line chart for bounded Live Monitor session history."""

    def __init__(self, title: str, unit: str = "", fixed_max: float | None = None) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.add_css_class("history-chart-card")
        self.set_hexpand(True)
        self.values: list[float] = []
        self.unit = unit
        self.fixed_max = fixed_max

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        heading = Gtk.Label(label=title, xalign=0)
        heading.add_css_class("card-title")
        heading.set_hexpand(True)
        header.append(heading)
        self.summary = Gtk.Label(label="Waiting for samples", xalign=1)
        self.summary.add_css_class("chart-summary")
        header.append(self.summary)
        self.append(header)

        self.area = Gtk.DrawingArea()
        self.area.set_content_width(360)
        self.area.set_content_height(142)
        self.area.set_hexpand(True)
        self.area.set_draw_func(self._draw)
        self.append(self.area)

        self.detail = Gtk.Label(label="Current session", xalign=0)
        self.detail.add_css_class("section-detail")
        self.append(self.detail)

    def update_values(self, values: list[float], detail: str = "Current session") -> None:
        self.values = [float(value) for value in values]
        self.detail.set_label(detail)
        if self.values:
            self.summary.set_label(
                f"Now {self.values[-1]:.1f}{self.unit} • Peak {max(self.values):.1f}{self.unit}"
            )
        else:
            self.summary.set_label("No readable samples")
        self.area.queue_draw()

    def _draw(self, _area: Gtk.DrawingArea, context: object, width: int, height: int) -> None:
        if width <= 2 or height <= 2:
            return
        # Neutral theme-friendly canvas and grid.
        context.set_source_rgba(0.5, 0.5, 0.5, 0.08)
        context.rectangle(0, 0, width, height)
        context.fill()
        context.set_line_width(1.0)
        context.set_source_rgba(0.5, 0.5, 0.5, 0.16)
        for fraction in (0.25, 0.5, 0.75):
            y = height * fraction
            context.move_to(0, y)
            context.line_to(width, y)
        context.stroke()
        if len(self.values) < 2:
            return
        maximum = self.fixed_max if self.fixed_max is not None else max(self.values)
        maximum = max(1.0, maximum)
        minimum = 0.0
        span = max(1.0, maximum - minimum)
        context.set_source_rgba(0.20, 0.55, 0.85, 0.95)
        context.set_line_width(2.2)
        last_index = len(self.values) - 1
        for index, value in enumerate(self.values):
            x = index / last_index * max(1, width - 2) + 1
            normalized = max(0.0, min(1.0, (value - minimum) / span))
            y = height - (normalized * max(1, height - 8)) - 4
            if index == 0:
                context.move_to(x, y)
            else:
                context.line_to(x, y)
        context.stroke()
