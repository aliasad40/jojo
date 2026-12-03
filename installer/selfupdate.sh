#!/usr/bin/env bash
# Self-update to a GitHub release tag, with auto-rollback. Runs as root in the transient unit
# icpanel-selfupdate (started by icpanel-service-control self-update), so update.sh stopping icpanel-web
# does not kill it. Steps: download the tag tarball, snapshot the current code, back up (the rollback
# point), apply the new release, health-check; on failure put the old code + database back and restart.
set -Eeuo pipefail

LIB_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/lib" && pwd)
# shellcheck source=installer/lib/common.sh
. "${LIB_DIR}/common.sh"

readonly REPO="aliasad40/jojo"
readonly STATE=/run/icpanel-update.state
readonly ROLLBACK_DIR="${DATA_DIR}/rollback"
readonly BACKUP_KEY=/root/icpanel-backup-key.txt
WORK=""

state() { printf '%s %s\n' "$1" "$2" > "${STATE}"; chmod 0644 "${STATE}" 2> /dev/null || true; }
fail_state() { state failed "$1"; exit 1; }
# shellcheck disable=SC2317,SC2329  # invoked via trap cleanup EXIT
cleanup() { [[ -z ${WORK} ]] || rm -rf "${WORK}"; }

main() {
  [[ ${EUID} -eq 0 ]] || die "Run as root"
  local version=${1:-}
  [[ ${version} =~ ^[0-9]+(\.[0-9]+){1,3}$ ]] || fail_state "bad version"
  trap cleanup EXIT
  trap 'state failed "Update error (journalctl -u icpanel-selfupdate)"' ERR

  WORK=$(mktemp -d "${DATA_DIR}/.selfupdate.XXXXXX")
  state running "Downloading ${version}"
  curl -fsSL --max-time 180 -o "${WORK}/rel.tar.gz" \
    "https://github.com/${REPO}/archive/refs/tags/v${version}.tar.gz"
  tar -xzf "${WORK}/rel.tar.gz" -C "${WORK}"
  local rel
  rel=$(find "${WORK}" -mindepth 1 -maxdepth 1 -type d | head -1)
  [[ -f ${rel}/install.sh && -f ${rel}/app/manage.py && -f ${rel}/VERSION ]] || fail_state "release ${version} is incomplete"
  [[ $(tr -d '[:space:]' < "${rel}/VERSION") == "${version}" ]] || fail_state "release VERSION does not match ${version}"

  # Snapshot the running code so a failed update can be put back exactly.
  state running "Preparing rollback point"
  rm -rf "${ROLLBACK_DIR}"
  mkdir -p "${ROLLBACK_DIR}"
  cp -a "${ICPANEL_HOME}/app" "${ICPANEL_HOME}/installer" "${ICPANEL_HOME}/VERSION" \
    "${ICPANEL_HOME}/requirements.txt" "${ROLLBACK_DIR}/"

  # Encrypted backup = the data rollback point (pre-update schema, restored under the old code).
  state running "Backing up"
  "${ICPANEL_HOME}/installer/backup.sh"
  local backup
  backup=$(find "${BACKUP_DIR}" -maxdepth 1 -name 'icpanel-*.tar.age' -printf '%T@ %p\n' \
    | sort -nr | head -1 | cut -d' ' -f2-)

  # Apply the new release and verify it.
  state running "Installing ${version}"
  if "${rel}/installer/update.sh" && "${ICPANEL_HOME}/installer/healthcheck.sh"; then
    state "done" "Updated to ${version}"
    trap - ERR
    exit 0
  fi

  # Rollback: old code first (so migrate uses the old migration set), then the pre-update database.
  trap - ERR
  state running "Update failed - rolling back"
  rsync -a --delete "${ROLLBACK_DIR}/app/" "${ICPANEL_HOME}/app/"
  rsync -a --delete "${ROLLBACK_DIR}/installer/" "${ICPANEL_HOME}/installer/"
  install -m 0644 "${ROLLBACK_DIR}/VERSION" "${ICPANEL_HOME}/VERSION"
  install -m 0644 "${ROLLBACK_DIR}/requirements.txt" "${ICPANEL_HOME}/requirements.txt"
  "${ICPANEL_HOME}/venv/bin/pip" install --disable-pip-version-check --no-input -q \
    -r "${ICPANEL_HOME}/requirements.txt" || true
  if [[ -n ${backup} && -f ${BACKUP_KEY} ]]; then
    "${ICPANEL_HOME}/installer/restore.sh" --yes "${backup}" "${BACKUP_KEY}" || true
  else
    systemctl restart icpanel-web.service icpanel-nms.service freeradius.service 2> /dev/null || true
  fi
  state failed "Update to ${version} failed; rolled back to the previous version"
  exit 1
}

main "$@"
