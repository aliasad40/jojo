# shellcheck shell=bash
# Step 9: rsyslog receives router syslog on UDP 514 into one file per router IP per day.
# No logrotate for these files: integrity_run gzips them, retention_run deletes them after 400 days.

# Ubuntu's rsyslog drops privileges to "syslog"; it must create files, the panel (group icpanel) must
# read and delete them, hence setgid group-writable directories.
syslog_owner() { if id -u syslog > /dev/null 2>&1; then printf syslog; else printf root; fi; }

step_rsyslog() {
  log "Step 9/15: rsyslog (UDP 514)"
  install -d -m 2770 -o "$(syslog_owner)" -g icpanel "${SYSLOG_DIR}"
  render "${ROOT_DIR}/deploy/rsyslog/30-icpanel.conf" /etc/rsyslog.d/30-icpanel.conf 0644 root:root \
    "@SYSLOG_DIR@=${SYSLOG_DIR}"
  local check
  if ! check=$(rsyslogd -N1 2>&1); then
    printf '%s\n' "${check}" | tail -n 15 >&2
    die "rsyslog config check failed (output above)"
  fi
  systemctl enable rsyslog
  if (( RENDER_CHANGED )) || ! systemctl is-active --quiet rsyslog; then systemctl restart rsyslog; fi
}
