# SentryPulse 1.9.5

SentryPulse is an adaptive Linux system monitor, diagnostic centre and supervised AI control interface. It follows one product rule: **detect first, recommend second, install only with approval**.

## Highlights

- Responsive Sentinel Mode with live CPU, memory, storage, network, thermal and GPU telemetry
- Process and systemd service inspection with supervised controls
- Evidence-based system recommendations
- Local Ollama integration and offline push-to-talk support
- Fast deterministic voice commands for common telemetry questions
- Historical graphs, alerts, diagnostic bundles and health comparisons
- MPL-2.0 licensed source

## Install the standalone package

```bash
sudo apt install ./sentrypulse_1.9.5_all.deb
```

A manually downloaded `.deb` has no repository identity, so graphical Software tools may report that no software source is included. That is expected. The source tree includes `repository/` tooling for publishing a signed APT repository through GitHub Pages.

## Project links

- Source: https://github.com/Fubar121/sentrypulse
- Issues: https://github.com/Fubar121/sentrypulse/issues
- Releases: https://github.com/Fubar121/sentrypulse/releases

## License

SentryPulse 1.7.0 and later are distributed under the Mozilla Public License 2.0. See `LICENSE`, `LICENSE-TRANSITION.md`, `THIRD_PARTY_NOTICES.md`, and `LEGAL-AUDIT.md`.

## Development

```bash
PYTHONPATH=src python3 -m sentrypulse
PYTHONPATH=src pytest -q
./build-deb.sh
```

## Repository publishing

See `REPOSITORY-SETUP.md` and the scripts under `repository/`. A signing key is deliberately not included.
