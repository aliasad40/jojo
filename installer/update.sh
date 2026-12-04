#!/usr/bin/env bash
# Update to the release this script ships with: encrypted backup first (the rollback path), then the
# installer steps without prompts or seeding (new code, pip, migrate, collectstatic, configs, restart).
# An install from before Alog gets it here (step 4b): ClickHouse, Redis, receiver on 514.
# Usage: tar xzf icpanel-<version>.tar.gz && sudo icpanel-<version>/installer/update.sh
# Rollback: sudo installer/restore.sh <the pre-update backup> <private key>, then update.sh of the old release.
set -Eeuo pipefail

ROOT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
readonly ROOT_DIR

if [[ ${ROOT_DIR} == /opt/icpanel || ! -f ${ROOT_DIR}/install.sh || ! -f ${ROOT_DIR}/app/manage.py ]]; then
  printf 'ERROR: run update.sh from an extracted release: icpanel-<version>/installer/update.sh\n' >&2
  exit 1
fi
# The manual deploy recipe moves each earlier /root/icpanel-new aside; name the leftovers (nothing is deleted).
if [[ ${ROOT_DIR} == /root/icpanel-new* ]]; then
  for old in /root/icpanel-new*; do
    if [[ -d ${old} && ${old} != "${ROOT_DIR}" ]]; then printf 'NOTE: old release copy %s can be removed
' "${old}"; fi
  done
fi
exec "${ROOT_DIR}/install.sh" --update
