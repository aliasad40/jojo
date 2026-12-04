#!/usr/bin/env bash
# Restore an encrypted backup: database, /etc/icpanel and the uploaded logo. Destroys the current database.
# Usage: sudo restore.sh [--yes] [--panel-user NAME] <icpanel-YYYYmmdd-HHMM.tar.age> <age private key file>
#   --yes         no prompts (the panel's Settings > Backup > Restore asked already); a failed safety backup aborts
#   --panel-user  who started it from the panel, for the audit row written into the restored database
# On a new server run install.sh first (any answers), then this. Flows and syslog come from the off-site copy
# or an Archive Export. A backup of the current state is taken first (the way back from a wrong restore).
# Progress for the panel: /run/icpanel-restore.state ("<state> <step>").
# The archive is untrusted (the panel accepts any key): only regular files are extracted, owners and modes are
# not kept, and of /etc/icpanel only BACKUP_KEYS are taken. Everything else there (addresses, DB and ClickHouse
# passwords, TLS, backup.pub, off-site key) stays this server's. Alog's NAT logs are per server, never restored.
set -Eeuo pipefail

LIB_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/lib" && pwd)
# shellcheck source=installer/lib/common.sh
. "${LIB_DIR}/common.sh"

WORK=""
STATE_FILE=/run/icpanel-restore.state
PANEL_STOPPED=0
# Taken from the backup's icpanel.env: they must match its data (encrypted fields, sessions, RADIUS self-test user).
readonly BACKUP_KEYS=(ICPANEL_SECRET_KEY ICPANEL_FERNET_KEY ICPANEL_SELFTEST_PASSWORD)

state() {  # STATE STEP...: read by the panel's restore page (not secret)
  printf '%s %s\n' "$1" "${*:2}" > "${STATE_FILE}.tmp"
  chmod 0644 "${STATE_FILE}.tmp"
  mv -f "${STATE_FILE}.tmp" "${STATE_FILE}"
}

finish() {
  local rc=$1
  [[ -z ${WORK} ]] || rm -rf "${WORK}"
  if (( rc != 0 )); then
    if (( PANEL_STOPPED )); then
      state failed "Restore failed part-way (journalctl -u icpanel-restore). Restore the pre-restore backup."
      start_panel || true  # bring the panel back so the failure can be seen
    else
      state failed "Restore failed before anything was changed (wrong key or file? journalctl -u icpanel-restore)."
    fi
  fi
}

stop_panel() {
  local units
  # Not the units this may run in (it would stop itself): icpanel-restore (a restore started from the panel)
  # and icpanel-selfupdate (selfupdate.sh's rollback).
  units=$(systemctl list-units --all --plain --no-legend 'icpanel-*' \
    | awk '$1 != "icpanel-restore.service" && $1 != "icpanel-selfupdate.service" {print $1}')
  # shellcheck disable=SC2086  # unit names have no spaces
  [[ -z ${units} ]] || systemctl stop ${units}
  systemctl stop freeradius
}

start_panel() {
  systemctl start freeradius icpanel-web.service icpanel-nms.service
  systemctl start 'icpanel-*.timer'
}

# Decrypt and extract into WORK, then refuse anything but plain files and directories (no symlinks, hardlinks
# or devices). GNU tar skips "../" members and creates symlinks only at the end, so nothing lands outside WORK.
extract_backup() {
  local backup=$1 key=$2 bad
  age -d -i "${key}" "${backup}" | tar -xf - -C "${WORK}" --no-same-owner --no-same-permissions
  bad=$(find "${WORK}" -mindepth 1 \( \( ! -type f ! -type d \) -o \( -type f -links +1 \) \) -print -quit)
  [[ -z ${bad} ]] || die "Refused: the backup holds a link or special file (${bad#"${WORK}"/})"
  chmod -R a-st,go-w "${WORK}"
  [[ -s ${WORK}/icpanel.dump && -s ${WORK}/etc/icpanel/icpanel.env ]] || die "Not an icpanel backup"
}

# Only BACKUP_KEYS come from the backup, each checked; the rest of icpanel.env stays this server's.
restore_env() {
  local k value
  for k in "${BACKUP_KEYS[@]}"; do
    value=$(env_get "${k}" "${WORK}/etc/icpanel/icpanel.env")
    [[ ${value} =~ ^[A-Za-z0-9_+/=.:-]{16,200}$ ]] || die "The backup's ${k} is missing or not a plain value"
    env_set "${k}" "${value}"
  done
}

restore_database() {
  local password
  password=$(env_get ICPANEL_DB_PASSWORD)
  [[ ${password} =~ ^[0-9a-f]{32,}$ ]] || die "ICPANEL_DB_PASSWORD is not hex"
  (cd / && runuser -u postgres -- dropdb --if-exists --force "${DB_NAME}")
  (cd / && runuser -u postgres -- createdb -O "${DB_USER}" -E UTF8 -T template0 "${DB_NAME}")
  # The dump is untrusted: load it as the panel's own role, never as the postgres superuser. Password through
  # the environment (not argv); the database is owned by that role.
  PGPASSWORD=${password} pg_restore --exit-on-error --no-owner --no-privileges \
    -h "$(env_get ICPANEL_DB_HOST)" -p "$(env_get ICPANEL_DB_PORT)" -U "${DB_USER}" -d "${DB_NAME}" \
    < "${WORK}/icpanel.dump"
}

main() {
  [[ ${EUID} -eq 0 ]] || die "Run as root"
  trap 'finish $?' EXIT  # from here on every exit leaves a final state for the panel's progress page
  local yes=0 panel_user="" answer
  while [[ ${1:-} == --* ]]; do
    case $1 in
      --yes) yes=1; shift ;;
      --panel-user) panel_user=${2:-}; shift 2 ;;
      *) die "Unknown option $1" ;;
    esac
  done
  [[ $# -eq 2 ]] || die "Usage: restore.sh [--yes] [--panel-user NAME] <backup.tar.age> <age private key file>"
  [[ -z ${panel_user} || ${panel_user} =~ ^[A-Za-z0-9@.+_-]{1,150}$ ]] || die "Bad --panel-user"
  local backup=$1 key=$2
  [[ -r ${backup} ]] || die "Cannot read ${backup}"
  [[ -r ${key} ]] || die "Cannot read ${key}"
  [[ -x ${MANAGE} ]] || die "icpanel is not installed here; run install.sh first"

  rm -rf /var/tmp/icpanel-restore.*  # plaintext left by a restore cut short by a crash or reboot
  WORK=$(mktemp -d /var/tmp/icpanel-restore.XXXXXX)
  state running "Decrypting the backup"
  log "Decrypting ${backup}"
  extract_backup "${backup}" "${key}"

  if (( ! yes )); then
    read -r -p "This REPLACES the database, /etc/icpanel and the logo on $(hostname). Type RESTORE: " answer
    [[ ${answer} == RESTORE ]] || die "Aborted"
  fi

  # Safety copy of what is about to be dropped (with this server's backup key).
  state running "Backing up the current state first"
  log "Backup of the current state before the restore"
  if ! "${ICPANEL_HOME}/installer/backup.sh"; then
    (( ! yes )) || die "The safety backup failed; nothing was changed"
    read -r -p "The safety backup FAILED. Type CONTINUE to restore anyway without one: " answer
    [[ ${answer} == CONTINUE ]] || die "Aborted"
  fi

  state running "Stopping the panel"
  PANEL_STOPPED=1
  stop_panel
  state running "Restoring settings and pictures"
  restore_env
  if [[ -d ${WORK}/${MEDIA_DIR#/} ]]; then
    rsync -r -t -p --no-links --delete "${WORK}/${MEDIA_DIR#/}/" "${MEDIA_DIR}/"
    chown -R icpanel:icpanel "${MEDIA_DIR}"
  fi
  state running "Restoring the database"
  restore_database
  as_icpanel migrate --noinput
  [[ -z ${panel_user} ]] || as_icpanel restore_note --file="$(basename -- "${backup}")" --user="${panel_user}"
  "${NAS_SYNC}"
  state running "Starting the panel"
  start_panel
  PANEL_STOPPED=0
  state "done" "Restore finished. Log in with the accounts from the backup."
  log "Restore done. Check with: sudo ${ICPANEL_HOME}/installer/healthcheck.sh"
}

main "$@"
