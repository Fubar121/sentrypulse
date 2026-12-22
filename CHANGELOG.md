# Changelog

## 1.9.5 - 2026-08-02

- Enriches Debian and AppStream project, license, source, issue and maintainer metadata.
- Removes duplicate AppStream release records.
- Adds standalone-install documentation and signed APT repository publishing tools.

## 1.9.4 - 2026-08-02

- Removed fixed child minimums that could force maximized Sentinel windows beneath desktop panels and docks.
- Added continuous allocation-based sizing for the core, log, side columns, and command rail.
- Rebuilt the command rail as a responsive grid that reflows on compact and narrow windows.
- Lowered the true minimum window size and retained scrolling as a final safety fallback.

## 1.9.3 - 2026-08-02

- Rebuilt Sentinel Mode around live responsive breakpoints using GTK logical pixels.
- Added large, standard, compact and narrow layouts that reflow while the window is resized.
- Added a body-level scrolling fallback so controls cannot be clipped on small screens or high display scaling.
- Added adaptive core, log, side-column, command-rail and sparkline sizing.
- Added compact icon-only command actions in the narrowest layout while retaining tooltips and emergency controls.

## 1.9.2 - 2026-08-02

- Replaces the wasted Sentinel footer area with a permanent bottom command rail.
- Moves System Briefing, Refresh Telemetry, Open Action Plan, and Push to Talk into the command rail.
- Moves Exit Sentinel and Kill Agent into the always-visible right side of the command rail.
- Removes the duplicate All Systems Nominal indicator and the unnecessary right-column Quick Actions panel.
- Expands AppStream metadata with developer, license, content-rating, release, support, and installation details.
- Adds a repository publishing plan for future signed APT updates.

## 1.9.1 - 2026-08-02

- Added a deterministic Sentinel fast-command router ahead of Ollama.
- Common voice questions about system briefing, CPU, memory, storage, temperature, network rates, busiest processes, and failed-service checks now answer directly from live evidence.
- Fast commands avoid model loading and should return in roughly a second once transcription completes.
- Ambiguous and open-ended questions continue to the configured local AI provider.
- Audit records distinguish fast-router answers from model-generated answers.

## 1.9.0 - 2026-08-02

- Reoriented the default interface around system monitoring, core health, security, maintenance, recommendations and supervised AI.
- Added a provider-neutral adaptive recommendation engine with priority, evidence, benefit, change risk, review, AI explanation and ignore controls.
- Missing optional providers are hidden by default and are never treated as faults.
- Added an opt-in Optional Ideas view for synchronization, phone integration, outbound monitoring, gaming tools, ZRAM and similar capabilities.
- Replaced the Add-ons and provider-specific backup preference pages with Recommendations settings.
- Removed provider packages from Debian Recommends so installing SentryPulse does not silently shape the workstation.
- Updated the local AI prompt to detect first, avoid generic package checklists and separate required maintenance from optional capabilities.

# SentryPulse 1.8.6

- Made Sentinel responsive to maximized desktops with persistent docks and panels.
- Added independently scrollable telemetry and control columns.
- Bounded the Sentinel log so it cannot push controls below the window.
- Added a protected bottom safe area outside true full-screen mode.
- Rebuilt Quick Action buttons with persistent text labels and directional affordances.
- Reduced card spacing and core minimum dimensions for standard-height displays.

# SentryPulse 1.8.5

## Fixed

- Corrected the Sentinel top-level content API after the move to `Gtk.ApplicationWindow`.
- Sentinel now attaches its interface with `set_child()`, preventing the startup hang introduced in 1.8.4.
- Added a regression test that rejects Adwaita-only `set_content()` calls in the GTK Sentinel shell.

# SentryPulse 1.8.4

## Fixed

- Fixed an immediate Sentinel startup crash caused by calling `gtk_window_set_titlebar()` on `AdwApplicationWindow`, which Libadwaita explicitly forbids.
- Sentinel now uses `GtkApplicationWindow` as its top-level shell while retaining Adwaita widgets and styling inside the window.
- Standard minimize, maximize, restore, resize, close, F11 full-screen, and Escape behavior remain available.

# SentryPulse 1.8.3

- Converted Sentinel Mode from forced full-screen into a normal decorated application window.
- Added standard minimize, maximize/restore, and close controls.
- Starts maximized by default while preserving optional full-screen startup.
- F11 toggles immersive full-screen; Escape leaves full-screen before closing Sentinel.
- Remembers Sentinel's normal window size and maximized preference.
- Preserved main-window minimize/restore behavior and all supervised-control boundaries.

# SentryPulse 1.8.1

- Fixed push-to-talk answers so completed local AI and rule-engine responses reliably enter the same local speech path as manual briefings.
- Removed a redundant nested GLib callback that could prevent the speaking state from starting.
- Voice failures can now be spoken locally when speech output is enabled.
- Added a safe, opt-in “Launch directly into Sentinel Mode” preference.
- Added a first-run startup choice: Sentinel by default, standard mode, or ask later.
- Sentinel startup still initializes the recoverable standard window first and preserves Escape/Exit fallback behavior.

# SentryPulse 1.8.0

- Adds offline push-to-talk recording with immediate deletion of temporary audio after transcription.
- Supports local Vosk models or whisper.cpp model files for speech recognition.
- Adds local text-to-speech through Speech Dispatcher or eSpeak.
- Adds spoken system briefings and locally generated voice answers inside Sentinel Mode.
- Adds explicit microphone, model, device, speech, and privacy preferences.
- Connects voice questions to the existing local Ollama or rule-based assistant without granting extra execution authority.
- Adds listening, thinking, speaking, and observing animation states.
- Replaces the visible animation seam with elapsed-time continuous phase motion.


## 1.7.2 - 2026-07-31

- Rebuilt Sentinel Mode to match the approved three-column command-deck concept.
- Added live telemetry cards with compact Cairo sparklines.
- Added an original state-aware animated Sentinel core with breathing, orbital and radar motion.
- Added a live Sentinel event log, explicit permission panel, pending approval panel and quick actions.
- Preserved permanent Exit Sentinel and Kill Agent controls, approval gating and no-microphone status.

## 1.7.1 - 2026-07-31

- Minimize the main SentryPulse window after Sentinel Mode is visible, avoiding competing control surfaces.
- Restore the main window safely when Sentinel exits, including Escape, the Exit button, window-manager close, and Action Plan handoff.
- Preserve a main window that was already minimized before Sentinel opened.
- Add a default-on “Minimize main window in Sentinel Mode” preference.
- Keep Sentinel independent of its parent window so minimizing the control centre cannot minimize the Sentinel display.

## 1.7.0 - 2026-07-30

- Relicensed SentryPulse 1.7.0 and later project-controlled source and assets under the Mozilla Public License 2.0, while documenting that earlier MIT releases remain available under their original license.
- Added SPDX identifiers, a machine-readable Debian copyright file, contributor information, code-origin notes, third-party notices, and a maintainer licensing audit.
- Added a unified System, Light, Dark, and Sentinel appearance framework.
- Refined cards, buttons, typography, hover states, spacing, and visual hierarchy across the application.
- Added the original Sentinel visual theme using the existing pulse-core identity.
- Added the Sentinel Mode foundation: full-screen local telemetry, animated original pulse core, written system briefing, current AI permission and approval-queue visibility, Refresh, Action Plan, Exit Sentinel, and Kill Agent controls.
- Sentinel Mode grants no additional authority, activates no microphone, and routes all changes back through normal SentryPulse approvals.
- Added reduced-motion and start-full-screen preferences for Sentinel Mode.
- Expanded About with MPL-2.0, contributors, license, notices, and direct Sentinel Mode access.
- Added a one-time 1.7 introduction that explains the license and safety boundaries.

## 1.6.1 - 2026-07-30

- Fixed notification clearing stalls by updating GTK immediately, serializing atomic persistence in a background worker, coalescing rapid writes, and eliminating duplicate list rebuilds.

## 1.6.0 - 2026-07-30

- Added bounded current-session history graphs, GPU telemetry, sustained threshold alerts, identity-safe process history, two-snapshot health comparisons, and richer diagnostic bundles.
- Removed the duplicate header update control and navigation-only buttons from Preferences while preserving useful contextual actions.

## 1.5.0 - 2026-07-30

- Connected Ollama and the rule-based fallback to a structured current Live Monitor snapshot, including CPU, memory, disk, network, temperature and sampled process evidence.
- Added a preference to include or withhold Live Monitor evidence from local AI prompts.
- Added process inspection, per-process AI analysis, normal End and Force Stop controls.
- Added a narrow installed control helper that accepts no arbitrary commands, rechecks process start time before signalling, and blocks PID 1 and the SentryPulse process.
- Added system and user systemd service collection with separate running and startup states.
- Added service status, logs, AI explanation, Start, Stop, Restart, Enable and Disable controls.
- Routed every process and service change through registered runtime ActionSpec objects, exact command preview, risk classification, explicit approval, PolicyKit when needed, and the append-only audit trail.
- Added filtering for process and service views and a failed-services shortcut.
- Added GTK application-name, program-name, default-icon and StartupWMClass integration to improve the running application icon.

## 1.4.1 - 2026-07-30

- Replaced the distro-specific Zorin Connect feature surface with neutral **Phone Integration** controls.
- Added desktop-aware detection for Zorin Connect, GSConnect and KDE Connect.
- Added provider recommendations based on distribution, desktop environment and configured package sources.
- Added safe APT installation of the recommended provider through the existing allowlist, confirmation and PolicyKit flow.
- Added a platform-support layer that detects distribution, desktop environment and package manager as groundwork for future distro adapters.
- Added the detected platform to the About window.
- Preserved legacy Zorin Connect action IDs internally so older AI plans and ignored-action settings remain valid.

## 1.4.0 - 2026-07-30

- Renamed the application, Debian package, commands, desktop entry, application ID and user-facing branding to SentryPulse.
- Added a safe first-launch migration for preferences, notification history, cached state and the AI audit trail from the former application directories.
- Kept the former command names as compatibility wrappers so existing scripts and startup entries do not abruptly break.
- Added Debian `Provides`, `Replaces` and `Breaks` metadata so installing SentryPulse cleanly replaces the former package.
- Preserved the original platform-neutral pulse icon under the new SentryPulse application ID.
- Updated reports, notifications, About, update checks, documentation and package paths to the new identity.
- Kept Zorin Connect as an optional feature name where it refers to the actual integration, not the application brand.

## 1.3.0 - 2026-07-30

- Added the original built-in Live Monitor as a top-level module.
- Added live total and per-core CPU, load average, memory, swap, root storage, disk I/O, network I/O, temperature, uptime and process readings.
- Live Monitor reads Linux procfs and sysfs directly and refreshes only while its page is open.
- Added a read-only process view. Process termination and service control remain reserved for a later approval-gated release.
- Replaced all external Mission Center routes and labels with the internal Live Monitor.
- Added a direct handoff from Live Monitor evidence to AI Control.
- Added contextual controls beneath AI answers: Install, Open or Review, Open section, Ignore and Build full plan.
- Contextual controls still use registered actions, explicit plan review, Approved Execution and PolicyKit where applicable.
- Added persistent ignored-recommendation tracking.
- Added a new original application icon.
- Added an About window with version, license, privacy, local-AI and release-note information.
- Added a functional SentryPulse update checker for configured APT sources and newer local `.deb` files in Downloads.
- The application never silently installs its own update.

## 1.2.1 - 2026-07-30

- Fixed Restore Guide and other text-report windows so the scrollable content expands to fill the window.
- Added a sensible minimum content height for guide, report, log and command-output windows.
- Updated OpenSnitch detection to recognize both `opensnitch.service` and legacy `opensnitchd.service` unit names.
- Added distinct OpenSnitch states for active daemon, enabled-but-inactive daemon, interface-only installation and missing service.

## 1.2.0 - 2026-07-30

- Added a complete Preferences and Tools centre.
- Added controls for AI, backups, add-ons, installs and update checks.
- Added more precise installed, configured, enabled and active state reporting for optional modules.

## 1.1.1 - 2026-07-30

- Replaced the compact GTK permission dropdown with an explicit, fixed-width permission menu.
- The current AI permission is now always visible.

## 1.1.0 - 2026-07-30

- Replaced the Assistant tab with supervised AI Control.
- Added deterministic registered-action plans, exact command previews, risk levels, rollback guidance, per-step approval, audit logging and Kill Agent locking.
- Fixed backup restore verification to use `restic-home-verify --full`.

## 1.0.0 - 2026-07-29

- First complete top-tabbed release with expanded diagnostics, safe actions, notifications, preferences, reports and optional Ollama integration.
