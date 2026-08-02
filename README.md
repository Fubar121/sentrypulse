# SentryPulse 1.7.2

## 1.9 product direction

SentryPulse follows **detect first, recommend second, install only with approval**. The default interface focuses on live monitoring, core diagnostics, security, maintenance and adaptive recommendations. Optional providers such as backup tools, synchronization, phone integration, outbound monitoring, gaming utilities and compressed swap are detected when present and otherwise remain out of the core interface unless the user requests optional ideas.


SentryPulse is a safety-first GTK4 and Libadwaita workstation control centre for Linux. The current Debian package targets Debian and Ubuntu-family distributions while the application architecture remains distribution-neutral wherever practical.

It brings system health, protection, encrypted backups, restore verification, performance, live activity, firmware, devices, maintenance, reports and supervised local AI into one top-tabbed application.

Version 1.4.0 renames the project and package from **Zorin Mission Control** to **SentryPulse**. The installer replaces the former package, the application imports existing preferences and AI audit history on first launch, and legacy command names remain as compatibility wrappers.

Version 1.4.1 makes phone integration distribution-neutral. SentryPulse now detects Zorin Connect, GSConnect or KDE Connect, recommends the provider suited to the current desktop, and keeps installation inside the existing supervised action system.

Version 1.5.0 connects AI Control to current Live Monitor evidence and adds supervised process and systemd service control. Runtime actions are created only from current procfs or systemd records, show exact commands and risk guidance, revalidate process identity before signalling, and remain locked behind explicit approval and audit logging.

Version 1.6.0 adds bounded current-session graphs, GPU telemetry, sustained threshold alerts, identity-safe process history, two-snapshot health comparisons, and richer diagnostic bundles. It also removes the duplicate header update button and trims navigation-only buttons from Preferences.

Version 1.6.1 fixes notification-centre stalls by keeping GTK updates immediate, moving atomic notification persistence off the main thread, coalescing rapid writes, and eliminating duplicate list rebuilds.

Version 1.7.2 redesigns Sentinel Mode into a three-column full-screen HUD with live telemetry cards, sparklines, a state-aware animated core, a live event log, explicit permissions, pending approvals, and quick actions. It builds on the 1.7.0 license and visual foundation and adds automatic main-window minimization and safe restoration around Sentinel Mode. Version 1.7.0 moved the project to the **Mozilla Public License 2.0**, added a documented code-origin and dependency audit, introduced a unified System/Light/Dark/Sentinel theme framework, and added the first Sentinel Mode foundation. Sentinel Mode is an original full-screen telemetry and briefing display with a permanent Exit and Kill Agent control. It does not activate a microphone or bypass normal approvals.

## Main layout

- Dashboard
- Security
- Backup
- Performance
- Live Monitor
- Devices
- Maintenance
- AI Control
- Sentinel Mode (immersive secondary window)

Each major area has second-level navigation so the interface can grow without turning into a button thicket.

## Included capabilities

### Dashboard

- Weighted health score
- Grouped system state
- Background task activity
- Persistent notification history
- Compact in-app banners and toasts
- Automatic refresh interval

### Security

- AppArmor status
- UFW status and GUFW launch
- ClamAV daemon, updater and definition freshness
- Scheduled Downloads scanning
- Threat marker reporting without automatic deletion
- Lynis readiness and audit launch
- Flatseal permission management
- OpenSnitch daemon and interface state
- Safe installation paths for supported packages

### Backup and recovery

- Restic repository and schedule status
- Backup freshness
- Repository verification and stored-data proof
- Test-restore proof
- Backup, verification and test-restore actions
- Snapshot listing
- Safe restore guide
- Timeshift integration
- User timer display

### Performance and Live Monitor

- Kernel and power-profile status
- GameMode, MangoHud, ZRAM and EasyEffects integration
- Live total and per-core CPU usage
- Load averages, memory and swap
- Root filesystem capacity
- Disk and network transfer rates
- Temperature and uptime
- Process list with identity, command inspection and local AI analysis
- Identity-checked End and Force Stop controls with explicit approval
- System and user service state, startup state, status, logs and supervised controls
- Two-second metric refresh while Live Monitor is open
- Structured live evidence supplied to local AI when enabled

Live Monitor reads standard Linux `procfs`, `sysfs`, and systemd interfaces. It does not embed or copy Mission Center and it sends no telemetry.

### Devices and maintenance

- Desktop-aware Phone Integration status for Zorin Connect, GSConnect and KDE Connect
- Syncthing status, installation and local control panel
- fwupd and firmware refresh
- SMART tooling readiness
- OpenSnitch integration
- APT and Flatpak update status
- Failed units, timers, disk usage and recent priority errors
- Human-readable, JSON and privacy-conscious ZIP reports

### AI Control

- Rule-based explanations and optional local Ollama integration
- Locked, Observe, Recommend and Approved Execution permissions
- Deterministic plans built only from registered actions
- Exact command previews, risk labels and rollback guidance
- Per-step approval before AI-proposed execution
- Append-only local audit trail without stored question text
- Kill Agent control
- Contextual Install, Open, Review, Ignore and Build Plan controls
- No arbitrary shell authority

### Sentinel Mode

- Original full-screen spacecraft-console presentation
- Animated pulse core with reduced-motion option
- Live CPU, memory, storage, network, thermal, GPU and uptime telemetry
- Local written briefing based on current Live Monitor evidence
- Visible AI permission and pending approval count
- Permanent Refresh, Action Plan, Exit Sentinel and Kill Agent controls
- Automatic main-window minimization with safe restoration on exit
- No microphone, voice recognition, hidden actions or added command authority in 1.7.2

### About and updates

- Original SentryPulse icon
- About window with version, MPL-2.0 license, contributors, notices, privacy and AI details
- Release-notes viewer
- Update checks for configured APT sources and newer local `.deb` files
- No silent or automatic self-installation

## License

SentryPulse 1.7.2 is distributed under the Mozilla Public License 2.0 (`MPL-2.0`). Earlier releases remain under the license included with those releases. See `LICENSE`, `LICENSE-TRANSITION.md`, `THIRD_PARTY_NOTICES.md`, and `LEGAL-AUDIT.md`.

## Safety model

- User-entered text is never inserted into a shell command.
- Package installation is limited to an internal allowlist.
- Privileged actions use the normal PolicyKit authorization prompt.
- Destructive one-click restore overwrite is not provided.
- Malware detections are reported, not silently deleted.
- AI plans can reference only registered actions.
- Approved Execution still requires explicit per-step approval.
- Process and service controls are generated only from collected kernel or systemd records, revalidated where applicable, and require supervised approval.
- Reports are written with user-only permissions.

## Install or migrate

```bash
sudo apt install ./sentrypulse_1.7.2_all.deb
```

When `zorin-mission-control` 1.3.0 or earlier is installed, APT replaces it with `sentrypulse`. On the first SentryPulse launch, these user files are copied into the new locations without deleting the originals:

```text
~/.config/zorin-mission-control/  -> ~/.config/sentrypulse/
~/.local/state/zorin-mission-control/ -> ~/.local/state/sentrypulse/
~/.cache/zorin-mission-control/ -> ~/.cache/sentrypulse/
```

The former command names continue to launch SentryPulse for compatibility.

Launch from the application menu or run:

```bash
sentrypulse
```

## Health command

```bash
sentrypulse-health --json
sentrypulse-health --summary
sentrypulse-health --notify
sentrypulse-health --export "$HOME/Documents/sentrypulse-report"
sentrypulse-health --bundle
```

## Development

```bash
PYTHONPATH=src python3 -m sentrypulse
PYTHONPATH=src pytest -q
./build-deb.sh
```

The Debian package is written to `dist/`.

## Local files

```text
Configuration: ~/.config/sentrypulse/settings.json
State and control audit: ~/.local/state/sentrypulse/
Reports: ~/Documents/SentryPulse Reports/
```

## Uninstall

```bash
sudo apt remove sentrypulse
```

User preferences, history and reports are intentionally retained.

## Sentinel startup

Preferences can launch directly into Sentinel Mode after the standard control window initializes. Escape and Exit Sentinel always restore the standard interface.

## Package updates and repository status

SentryPulse currently ships as a standalone Debian package. Standalone packages do not automatically create an APT software source, so Software may correctly report that no repository is included. See `REPOSITORY-PLAN.md` for the signed APT publication plan. The application does not claim automatic repository updates until a real hosted and signed repository exists.
