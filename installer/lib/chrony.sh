# shellcheck shell=bash
# Step 10: chrony serves NTP to router IPs only. The `allow` lines live in /etc/chrony/conf.d/icpanel.conf,
# written by icpanel-nas-sync (step 13).

step_chrony() {
  log "Step 10/15: chrony"
  grep -qE '^confdir[[:space:]]+/etc/chrony/conf.d' /etc/chrony/chrony.conf \
    || die "/etc/chrony/chrony.conf does not read /etc/chrony/conf.d (expected on Ubuntu)"
  systemctl enable --now chrony
}
