# shellcheck shell=bash
# Step 13: the root helper the panel calls after router changes, its sudoers rule, a first run, then ufw on.

step_nas_sync() {
  log "Step 13/15: icpanel-nas-sync, sudoers, firewall rules"
  install -m 0755 -o root -g root "${ROOT_DIR}/deploy/bin/icpanel-nas-sync" "${NAS_SYNC}"
  local tmp
  tmp=$(mktemp)
  cp "${ROOT_DIR}/deploy/sudoers/icpanel" "${tmp}"
  visudo -cqf "${tmp}" || { rm -f "${tmp}"; die "sudoers rule failed visudo check"; }
  install -m 0440 -o root -g root "${tmp}" /etc/sudoers.d/icpanel
  rm -f "${tmp}"
  "${NAS_SYNC}"
  check_allow_list_lockout
  ufw --force enable > /dev/null
}
