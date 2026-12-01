# shellcheck shell=bash
# Step 15: health check and the summary for the admin.

step_finish() {
  log "Step 15/15: health check"
  "${ICPANEL_HOME}/installer/healthcheck.sh" || warn "The health check found problems (FAIL lines above)."
  print_summary
}

mikrotik_line() {
  if [[ -s ${MIKROTIK_SCRIPT} ]]; then
    printf '%s\n%s' "${MIKROTIK_SCRIPT}" \
      "                   Import it from a Safe Mode session, after taking an /export."
  else
    printf '%s' "none yet: add routers in Settings > Routers, then Download script"
  fi
}

admin_password_line() {
  if [[ -s ${ADMIN_PASSWORD_FILE} ]]; then
    printf '%s\n%s' "$(cat "${ADMIN_PASSWORD_FILE}")  (also in ${ADMIN_PASSWORD_FILE})" \
      "                   Log in, change it under Users, then delete that file."
  else
    printf '%s' "the one you entered"
  fi
}

print_summary() {
  cat <<SUMMARY

============================================================
 icpanel ${ICPANEL_VERSION} is ready
------------------------------------------------------------
 Panel URL:        https://${CFG[PANEL_HOST]}/
 Admin user:       ${CFG[ADMIN_USER]}
 Admin password:   $(admin_password_line)
 MikroTik script:  $(mikrotik_line)
 Off-site SSH key: add this line to the off-site server's authorized_keys:
                   $(cat "${OFFSITE_KEY}.pub")
SUMMARY
  if [[ -s ${BACKUP_PRIVATE_KEY} ]]; then
    cat <<KEY
------------------------------------------------------------
 BACKUP KEY: ${BACKUP_PRIVATE_KEY}
 Copy it OFF this server now, then delete it here.
 Without it no backup can be restored; while it stays here,
 anyone with root on this server can read every backup.
KEY
  fi
  if [[ -n ${CONFIG_FILE:-} ]]; then
    printf '%s\n' "------------------------------------------------------------" \
      " ${CONFIG_FILE} holds the admin password: delete it now."
  fi
  printf '%s\n' "============================================================"
}
