#!/usr/bin/env bash
# Self-update to a GitHub release tag, with auto-rollback. Runs as root in the transient unit
# icpanel-selfupdate (started by icpanel-service-control self-update), so update.sh stopping icpanel-web
# does not kill it. Steps: download the new and the installed release, snapshot the database, back up,
# apply the new release, health-check; on failure put the database back, then re-run the installed
# release's update path (code, root helper, sudoers, units, nginx, FreeRADIUS) and report what worked.
set -Eeuo pipefail

LIB_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/lib" && pwd)
# shellcheck source=installer/lib/common.sh
. "${LIB_DIR}/common.sh"

readonly REPO="aliasad40/jojo"
readonly STATE=/run/icpanel-update.state
readonly ROLLBACK_DIR="${DATA_DIR}/rollback"  # root only: holds a plaintext database dump while it is needed
readonly DB_SNAPSHOT="${ROLLBACK_DIR}/db.dump"
WORK=""

state() { printf '%s %s\n' "$1" "$2" > "${STATE}"; chmod 0644 "${STATE}" 2> /dev/null || true; }
fail_state() { state failed "$1"; exit 1; }
# shellcheck disable=SC2317,SC2329  # invoked via trap cleanup EXIT
cleanup() { [[ -z ${WORK} ]] || rm -rf "${WORK}"; }

# Download release v$1 into DIR ($2) and print the extracted release root; empty output when unusable.
# Uses the release asset icpanel-X.tar.gz (prefix icpanel-X/, built by .github/workflows/release.yml) and is
# checked against that release's SHA256SUMS before extracting. This catches a corrupt or altered download; it
# does not protect against a compromised GitHub account (both files come from there): that needs a signature
# made with a key the owner holds offline (a later step).
fetch_release() {
  local version=$1 dir=$2 rel
  local base="https://github.com/${REPO}/releases/download/v${version}" tarball="icpanel-${version}.tar.gz"
  curl -fsSL --max-time 180 -o "${dir}/${tarball}" "${base}/${tarball}" || return 0
  curl -fsSL --max-time 60 -o "${dir}/SHA256SUMS" "${base}/SHA256SUMS" || return 0
  (cd "${dir}" && sha256sum --check --strict --status SHA256SUMS) || { warn "${tarball}: checksum mismatch"; return 0; }
  tar -xzf "${dir}/${tarball}" -C "${dir}" || return 0
  rm -f "${dir}/${tarball}" "${dir}/SHA256SUMS"
  rel="${dir}/icpanel-${version}"
  [[ -n ${rel} && -f ${rel}/install.sh && -f ${rel}/installer/update.sh && -f ${rel}/app/manage.py \
    && -f ${rel}/VERSION ]] || return 0
  [[ $(tr -d '[:space:]' < "${rel}/VERSION") == "${version}" ]] || return 0
  printf '%s' "${rel}"
}

# As restore.sh: every icpanel unit and timer, except this one (it would stop itself).
stop_panel() {
  local units
  units=$(systemctl list-units --all --plain --no-legend 'icpanel-*' \
    | awk '$1 != "icpanel-selfupdate.service" && $1 != "icpanel-restore.service" {print $1}')
  # shellcheck disable=SC2086  # unit names have no spaces
  [[ -z ${units} ]] || systemctl stop ${units}
  systemctl stop freeradius
}

# Our own dump (root-only, taken minutes ago), so it loads as postgres like backup.sh dumps it; owners are kept.
# A fresh database, not pg_restore --clean: --clean leaves the tables the new release's migrations added.
restore_db_snapshot() {
  (cd / && runuser -u postgres -- dropdb --if-exists --force "${DB_NAME}") \
    && (cd / && runuser -u postgres -- createdb -O "${DB_USER}" -E UTF8 -T template0 "${DB_NAME}") \
    && (cd / && runuser -u postgres -- pg_restore --exit-on-error --single-transaction -d "${DB_NAME}") \
      < "${DB_SNAPSHOT}"
}

main() {
  [[ ${EUID} -eq 0 ]] || die "Run as root"
  local version=${1:-} old
  [[ ${version} =~ ^[0-9]+(\.[0-9]+){1,3}$ ]] || fail_state "bad version"
  old=$(tr -d '[:space:]' < "${ICPANEL_HOME}/VERSION")
  [[ ${old} =~ ^[0-9]+(\.[0-9]+){1,3}$ ]] || fail_state "installed version '${old}' is not a release; update by hand"
  trap cleanup EXIT
  trap 'state failed "Update error (journalctl -u icpanel-selfupdate)"' ERR

  WORK=$(mktemp -d "${DATA_DIR}/.selfupdate.XXXXXX")
  state running "Downloading ${version}"
  local rel
  rel=$(fetch_release "${version}" "${WORK}")
  [[ -n ${rel} ]] || fail_state "release ${version} could not be downloaded, failed its checksum or is incomplete"

  # Rollback point, taken before anything changes: the installed release (its update path puts back the
  # system files the new one replaces) and a database snapshot that needs no backup key.
  state running "Preparing rollback point"
  rm -rf "${ROLLBACK_DIR}"
  install -d -m 0700 -o root -g root "${ROLLBACK_DIR}"
  local oldrel
  oldrel=$(fetch_release "${old}" "${ROLLBACK_DIR}")
  [[ -n ${oldrel} ]] || fail_state "the installed release ${old} could not be downloaded or verified (rollback point); nothing changed"
  diff -rq --exclude=__pycache__ "${oldrel}/installer" "${ICPANEL_HOME}/installer" > /dev/null \
    || warn "installed scripts differ from release ${old}; a rollback installs release ${old}"
  (umask 077 && cd / && runuser -u postgres -- pg_dump -Fc "${DB_NAME}" > "${DB_SNAPSHOT}")

  # Encrypted backup as well (off-site copy, restorable with the backup key).
  state running "Backing up"
  "${ICPANEL_HOME}/installer/backup.sh"

  # Apply the new release and verify it.
  state running "Installing ${version}"
  if "${rel}/installer/update.sh" && "${ICPANEL_HOME}/installer/healthcheck.sh"; then
    rm -rf "${ROLLBACK_DIR}"  # no plaintext dump left behind
    state "done" "Updated to ${version}"
    trap - ERR
    exit 0
  fi

  # Rollback: the pre-update database first (panel stopped), then the old release's update path, whose
  # migrate is a no-op on that schema. It cannot start another self-update: icpanel-service-control refuses
  # one while this unit runs, and install.sh --update never starts one. Each failure is reported, none hidden.
  trap - ERR
  state running "Update failed - rolling back"
  local problems=()
  stop_panel || warn "could not stop every panel service"
  if restore_db_snapshot; then
    log "Database restored from ${DB_SNAPSHOT}"
  else
    problems+=("database NOT restored (snapshot kept: ${DB_SNAPSHOT})")
  fi
  if (( ${#problems[@]} )); then
    # Old code would migrate a broken database; keep what was installed and only bring services back.
    problems+=("version ${version} still installed")
    systemctl start freeradius icpanel-web.service icpanel-nms.service 'icpanel-*.timer' || true
  elif ! "${oldrel}/installer/update.sh"; then
    problems+=("reinstall of ${old} failed (journalctl -u icpanel-selfupdate)")
    systemctl start freeradius icpanel-web.service icpanel-nms.service 'icpanel-*.timer' || true
  else
    # stop_panel stopped every timer, and releases before 1.0.8 do not start them again after an update run.
    systemctl start 'icpanel-*.timer' || problems+=("timers not started (systemctl list-timers 'icpanel-*')")
  fi

  if (( ${#problems[@]} )); then
    state failed "Update to ${version} failed; rollback INCOMPLETE:$(printf ' %s;' "${problems[@]}")"
  else
    rm -rf "${ROLLBACK_DIR}"
    state failed "Update to ${version} failed; rolled back to ${old} (database and system files)"
  fi
  exit 1
}

main "$@"
