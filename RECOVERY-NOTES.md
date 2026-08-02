# Recovery notes

This project began as Zorin Mission Control 1.0.0, was advanced through the stable 1.3.0 build, and was renamed to SentryPulse in 1.4.0 so the product is not tied to a single Linux distribution.

The `src/` directory contains the readable Python application. `build-deb.sh` recreates the installable Debian package in `dist/`.

The rename migration deliberately:

- copies existing user settings and state rather than deleting the old directories
- preserves the AI audit trail
- migrates the old login health entry when SentryPulse first runs
- provides legacy command wrappers for scripts and old autostart entries
- uses Debian package replacement metadata to avoid two visible applications

The AI Control safety boundary remains deliberate:

- no `shell=True`
- no user text inserted into commands
- plans can reference only registered actions
- privileged operations retain PolicyKit or their normal authorization path
- Approved Execution requires per-step confirmation
- audit logs omit question text and command output

The Live Monitor control boundary remains deliberate in 1.5.0:

- Linux procfs and sysfs are read directly
- no Mission Center source or branding is embedded
- no telemetry is emitted
- process actions are built only from sampled procfs identities and recheck process start time before signalling
- service actions are built only from validated collected systemd unit names
- the installed helper has no generic shell or arbitrary-command mode
- every control action uses the same policy, exact-preview, approval, PolicyKit and audit layers

## Phone integration portability

SentryPulse 1.4.1 introduces `platform_support.py`, which detects the current distribution, desktop environment and package manager. Phone Integration uses that profile to detect Zorin Connect, GSConnect or KDE Connect and to recommend a provider. Automatic package installation remains APT-only in this package; other package-manager adapters are detected but not yet authorized to install software.


## License and Sentinel foundation in 1.7.0

- SentryPulse 1.7.0 is distributed under MPL-2.0; earlier releases remain under their accompanying MIT license.
- `LICENSE-TRANSITION.md`, `CODE-ORIGIN.md`, `THIRD_PARTY_NOTICES.md`, `LEGAL-AUDIT.md`, and Debian copyright metadata document the release boundary.
- Sentinel Mode is a presentation and evidence layer. It does not create arbitrary commands, activate a microphone, or bypass AI policy, approval, PolicyKit, process identity checks, service validation, or audit logging.
- Exit Sentinel and Kill Agent remain visibly available in the Sentinel header.

## Sentinel window lifecycle in 1.7.1

- `sentinel_minimize_main` defaults to true.
- The main window is minimized only after the independent Sentinel window is visible.
- Exiting Sentinel restores the main window only when SentryPulse minimized it.
- A previously minimized main window remains minimized.
- Application shutdown suppresses restoration to avoid reopening the window during exit.
