#!/usr/bin/env bash
# SPDX-License-Identifier: MPL-2.0
# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.

set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VERSION="1.9.5"
BUILD_DIR="${PROJECT_DIR}/build/package-root"
DIST_DIR="${PROJECT_DIR}/dist"
OUTPUT="${DIST_DIR}/sentrypulse_${VERSION}_all.deb"

rm -rf "${BUILD_DIR}"
mkdir -p \
  "${BUILD_DIR}/DEBIAN" \
  "${BUILD_DIR}/usr/bin" \
  "${BUILD_DIR}/usr/lib/sentrypulse" \
  "${BUILD_DIR}/usr/share/applications" \
  "${BUILD_DIR}/usr/share/doc/sentrypulse" \
  "${BUILD_DIR}/usr/share/icons/hicolor/scalable/apps" \
  "${BUILD_DIR}/usr/share/metainfo" \
  "${DIST_DIR}"

cp -a "${PROJECT_DIR}/packaging/DEBIAN/." "${BUILD_DIR}/DEBIAN/"
install -m 755 "${PROJECT_DIR}/bin/sentrypulse" "${BUILD_DIR}/usr/bin/sentrypulse"
install -m 755 "${PROJECT_DIR}/bin/sentrypulse-health" "${BUILD_DIR}/usr/bin/sentrypulse-health"
install -m 755 "${PROJECT_DIR}/bin/sentrypulse-startup-enable" "${BUILD_DIR}/usr/bin/sentrypulse-startup-enable"
install -m 755 "${PROJECT_DIR}/bin/sentrypulse-startup-disable" "${BUILD_DIR}/usr/bin/sentrypulse-startup-disable"
install -m 755 "${PROJECT_DIR}/bin/sentrypulse-control-helper" "${BUILD_DIR}/usr/lib/sentrypulse/sentrypulse-control-helper"
install -m 755 "${PROJECT_DIR}/bin/legacy-zorin-mission-control" "${BUILD_DIR}/usr/bin/zorin-mission-control"
install -m 755 "${PROJECT_DIR}/bin/legacy-zorin-mission-control-health" "${BUILD_DIR}/usr/bin/zorin-mission-control-health"
install -m 755 "${PROJECT_DIR}/bin/legacy-zorin-mission-control-startup-enable" "${BUILD_DIR}/usr/bin/zorin-mission-control-startup-enable"
install -m 755 "${PROJECT_DIR}/bin/legacy-zorin-mission-control-startup-disable" "${BUILD_DIR}/usr/bin/zorin-mission-control-startup-disable"
cp -a "${PROJECT_DIR}/src/sentrypulse" "${BUILD_DIR}/usr/lib/sentrypulse/"
find "${BUILD_DIR}/usr/lib/sentrypulse" -type d -name __pycache__ -prune -exec rm -rf {} +
find "${BUILD_DIR}/usr/lib/sentrypulse" -type f -name "*.py[co]" -delete
install -m 644 "${PROJECT_DIR}/data/sentrypulse.desktop" "${BUILD_DIR}/usr/share/applications/sentrypulse.desktop"
install -m 644 "${PROJECT_DIR}/data/io.sentrypulse.app.metainfo.xml" "${BUILD_DIR}/usr/share/metainfo/io.sentrypulse.app.metainfo.xml"
install -m 644 "${PROJECT_DIR}/data/icons/io.sentrypulse.app.svg" "${BUILD_DIR}/usr/share/icons/hicolor/scalable/apps/io.sentrypulse.app.svg"
ln -s io.sentrypulse.app.svg "${BUILD_DIR}/usr/share/icons/hicolor/scalable/apps/com.zorinmissioncontrol.app.svg"
install -m 644 "${PROJECT_DIR}/README.md" "${BUILD_DIR}/usr/share/doc/sentrypulse/README.md"
install -m 644 "${PROJECT_DIR}/INSTALL.md" "${BUILD_DIR}/usr/share/doc/sentrypulse/INSTALL.md"
install -m 644 "${PROJECT_DIR}/REPOSITORY-SETUP.md" "${BUILD_DIR}/usr/share/doc/sentrypulse/REPOSITORY-SETUP.md"
install -m 644 "${PROJECT_DIR}/CHANGELOG.md" "${BUILD_DIR}/usr/share/doc/sentrypulse/CHANGELOG.md"
install -m 644 "${PROJECT_DIR}/LICENSE" "${BUILD_DIR}/usr/share/doc/sentrypulse/LICENSE"
install -m 644 "${PROJECT_DIR}/CONTRIBUTORS.md" "${BUILD_DIR}/usr/share/doc/sentrypulse/CONTRIBUTORS.md"
install -m 644 "${PROJECT_DIR}/LICENSE-TRANSITION.md" "${BUILD_DIR}/usr/share/doc/sentrypulse/LICENSE-TRANSITION.md"
install -m 644 "${PROJECT_DIR}/CODE-ORIGIN.md" "${BUILD_DIR}/usr/share/doc/sentrypulse/CODE-ORIGIN.md"
install -m 644 "${PROJECT_DIR}/THIRD_PARTY_NOTICES.md" "${BUILD_DIR}/usr/share/doc/sentrypulse/THIRD_PARTY_NOTICES.md"
install -m 644 "${PROJECT_DIR}/LEGAL-AUDIT.md" "${BUILD_DIR}/usr/share/doc/sentrypulse/LEGAL-AUDIT.md"
install -m 644 "${PROJECT_DIR}/REPOSITORY-PLAN.md" "${BUILD_DIR}/usr/share/doc/sentrypulse/REPOSITORY-PLAN.md"
install -m 644 "${PROJECT_DIR}/packaging/copyright" "${BUILD_DIR}/usr/share/doc/sentrypulse/copyright"

find "${BUILD_DIR}" -type d -exec chmod 0755 {} +
find "${BUILD_DIR}" -type d -exec chmod g-s {} +
chmod 755 "${BUILD_DIR}/DEBIAN/postinst" "${BUILD_DIR}/DEBIAN/prerm"

dpkg-deb --build --root-owner-group "${BUILD_DIR}" "${OUTPUT}"
echo "Built ${OUTPUT}"
