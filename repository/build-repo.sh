#!/usr/bin/env bash
set -euo pipefail
KEY="${1:?usage: build-repo.sh GPG_FINGERPRINT}"
ROOT="$(cd "$(dirname "$0")" && pwd)"
PUB="$ROOT/public"; IN="$ROOT/incoming"
rm -rf "$PUB/dists" "$PUB/pool"; mkdir -p "$PUB/pool/main/s/sentrypulse" "$PUB/dists/stable/main/binary-all"
cp "$IN"/*.deb "$PUB/pool/main/s/sentrypulse/"
cd "$PUB"
dpkg-scanpackages --arch all pool /dev/null > dists/stable/main/binary-all/Packages
gzip -9kc dists/stable/main/binary-all/Packages > dists/stable/main/binary-all/Packages.gz
cat > dists/stable/Release <<EOF
Origin: SentryPulse
Label: SentryPulse
Suite: stable
Codename: stable
Architectures: all
Components: main
Description: SentryPulse stable packages
Date: $(date -Ru)
EOF
apt-ftparchive release dists/stable >> dists/stable/Release
gpg --batch --yes --local-user "$KEY" --clearsign -o dists/stable/InRelease dists/stable/Release
gpg --batch --yes --local-user "$KEY" -abs -o dists/stable/Release.gpg dists/stable/Release
