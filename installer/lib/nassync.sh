# shellcheck shell=bash
# Step 13: the root helpers the panel calls (icpanel-nas-sync after router changes, icpanel-service-control
# from the System page), their sudoers rules, a first nas-sync run, then ufw on.

step_nas_sync() {
  log "Step 12/14: icpanel-nas-sync, sudoers, firewall rules"
  install -m 0755 -o root -g root "${ROOT_DIR}/deploy/bin/icpanel-nas-sync" "${NAS_SYNC}"
  install -m 0755 -o root -g root "${ROOT_DIR}/deploy/bin/icpanel-service-control" "${SERVICE_CONTROL}"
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
