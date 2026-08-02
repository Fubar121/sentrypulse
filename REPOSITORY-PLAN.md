# SentryPulse repository publishing plan

SentryPulse 1.9.3 remains installable as a standalone signed-or-local Debian package. A public update repository is intentionally not claimed until the project has a real hosting location, signing identity, and recovery process.

## Recommended first repository

Use a small signed APT repository managed by **aptly**. Aptly supports controlled publication, immutable snapshots, deterministic promotion, and rollback. The repository should be served over HTTPS from a project-controlled domain or static object host.

## Required pieces

1. A permanent project domain and repository URL.
2. A dedicated offline GPG primary key and a restricted signing subkey.
3. Separate `testing` and `stable` publications.
4. CI that builds from tagged source, runs the full test suite, validates AppStream metadata, and verifies package contents.
5. SHA-256 release manifests and detached signatures.
6. A documented key-rotation and repository-recovery procedure.
7. Retention of previous stable packages for rollback.
8. Source archives published beside every binary package.

## Proposed layout

```text
repo/
├── dists/
│   ├── stable/
│   └── testing/
├── pool/main/s/sentrypulse/
├── keys/sentrypulse-archive-keyring.gpg
└── releases/
```

## Client installation flow

Once hosting and keys exist, publish a small `sentrypulse-archive-keyring` package and a `.sources` file. Do not use `apt-key`, and do not ask users to pipe remote shell scripts into root.

## Release promotion

1. Build and test a version from a signed tag.
2. Publish it to `testing`.
3. Verify upgrades and rollbacks on supported Debian/Ubuntu-family systems.
4. Promote the exact snapshot to `stable`.
5. Keep the previous stable snapshot available for emergency rollback.

## Current limitation

Until the repository exists, Software correctly warns that standalone `.deb` installations cannot receive automatic SentryPulse updates. The application update checker should continue looking for newer local packages and must not claim repository-backed updates are available.
