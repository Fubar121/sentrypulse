# Third-party notices and runtime dependencies

SentryPulse does not bundle the following projects. It uses them when installed on the host system, subject to each project's own license:

- Python 3 and its standard library
- PyGObject / GObject Introspection
- GTK 4
- Libadwaita
- PolicyKit
- systemd and systemctl
- Optional system tools including Ollama, Restic, rclone, fwupd, UFW, ClamAV, Timeshift, smartmontools, Syncthing, OpenSnitch, GSConnect, KDE Connect, GameMode, MangoHud, and vendor GPU utilities

The Debian package declares only runtime dependencies, recommendations, and suggestions. It does not vendor those projects' source or binaries.

The application metadata file uses the CC0-1.0 metadata-license convention. The application source and bundled project assets use MPL-2.0.
