#!/usr/bin/env bash
# icpanel installer. See docs/design-v2.md, "Installer and operations scripts".
# Re-running it repairs or updates the install; existing secrets and keys are never regenerated.
set -Eeuo pipefail

ROOT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
readonly ROOT_DIR

# shellcheck source=installer/lib/common.sh
. "${ROOT_DIR}/installer/lib/common.sh"
for _lib in preflight config packages system database alog app network freeradius legacylogs chrony web \
  firewall nassync keys finish; do
  # shellcheck source=/dev/null
  . "${ROOT_DIR}/installer/lib/${_lib}.sh"
done
unset _lib

INSTALL_MODE=install
CONFIG_FILE=""
INTERACTIVE=0

usage() {
  cat <<'EOF'
Usage: sudo ./install.sh [--interactive | --config FILE]

Installs or repairs the ISP Commencement Panel on Ubuntu 26.04 LTS.
With no option it asks nothing: defaults are used (server IP detected, self-signed HTTPS,
admin user "admin" with a random password in /root/icpanel-admin-password.txt, no router yet).
Company, city, logo, tax details and routers are then set in the web panel (Settings).

  --interactive   Ask for company, city, admin, server IP, HTTPS mode and first router.
  --config FILE   Unattended install: KEY=value answers (see installer/install.conf.example).
                  The file holds the admin password: delete it after the install.
  --update        Used by installer/update.sh: no prompts, reuses the saved answers, no seeding.
  -h, --help      This help.
EOF
}

parse_args() {
  while (( $# )); do
    case $1 in
      --config)
        [[ -n ${2:-} ]] || { usage >&2; exit 64; }
        CONFIG_FILE=$2
        shift 2
        ;;
      --update) INSTALL_MODE=update; shift ;;
      --interactive) INTERACTIVE=1; shift ;;
      -h | --help) usage; exit 0 ;;
      *) usage >&2; exit 64 ;;
    esac
  done
}

collect_answers() {
  if [[ ${INSTALL_MODE} == update ]]; then
    [[ -r ${ANSWERS_FILE} ]] || die "${ANSWERS_FILE} not found: run install.sh first"
    load_answers
  elif [[ -n ${CONFIG_FILE} ]]; then
    load_config_file "${CONFIG_FILE}"
  elif (( INTERACTIVE )); then
    prompt_config
  else
    auto_config
  fi
}

# Timers paused during an update, so billing/expiry/jobs/backup never run against half-updated code or schema.
# Started again on exit, also on failure; step_web adds the new release's timers to the list.
PAUSED_TIMERS=()
pause_timers() {
  # The trap first, also when none is active (a rolled-back update leaves them stopped): step_web adds the
  # release's timers to the list, and only this trap starts them again.
  trap resume_timers EXIT
  mapfile -t PAUSED_TIMERS < <(systemctl list-units --plain --no-legend --state=active 'icpanel-*.timer' | awk '{print $1}')
  (( ${#PAUSED_TIMERS[@]} )) || return 0
  log "Pausing timers until the update ends: ${PAUSED_TIMERS[*]}"
  systemctl stop "${PAUSED_TIMERS[@]}"
}

# shellcheck disable=SC2317,SC2329  # invoked via trap resume_timers EXIT
resume_timers() {
  (( ${#PAUSED_TIMERS[@]} )) || return 0
  systemctl start "${PAUSED_TIMERS[@]}" || warn "Could not start every timer: systemctl list-timers 'icpanel-*'"
  PAUSED_TIMERS=()
}

# Rollback path for updates: an encrypted backup taken with the currently installed scripts.
pre_update_backup() {
  if [[ -x ${ICPANEL_HOME}/installer/backup.sh && -s ${BACKUP_PUB} ]]; then
    log "Backup before update"
    "${ICPANEL_HOME}/installer/backup.sh"
  else
    warn "No backup taken before the update (backup script or key missing)"
  fi
}

main() {
  parse_args "$@"
  log "icpanel ${ICPANEL_VERSION} installer (${INSTALL_MODE})"
  preflight
  collect_answers
  if [[ ${INSTALL_MODE} == update ]]; then
    pause_timers
    pre_update_backup
  fi

  step_packages
  step_system
  save_answers
  step_database
  step_alog
  step_app
  step_network
  step_freeradius
  step_legacy_logs
  step_chrony
  step_web
  step_firewall
  step_nas_sync
  step_keys
  resume_timers  # every step is done: timers run again before step_finish's health check, which checks them
  step_finish
}

main "$@"
