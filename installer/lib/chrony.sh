# shellcheck shell=bash
# Step 10: chrony serves NTP to router IPs only. The `allow` lines live in /etc/chrony/conf.d/icpanel.conf,
# written by icpanel-nas-sync (step 13); icpanel-upstream.conf is the panel's set-ntp server.

readonly CHRONY_CLOCK_CONF=/etc/chrony/conf.d/icpanel-clock.conf

step_chrony() {
  log "Step 9/14: chrony"
  grep -qE '^confdir[[:space:]]+/etc/chrony/conf.d' /etc/chrony/chrony.conf \
    || die "/etc/chrony/chrony.conf does not read /etc/chrony/conf.d (expected on Ubuntu)"
  # Ubuntu ships NTS-only pools (TCP 4460, often blocked) and `makestep 1 3` (a large offset found later is
  # slewed for days). confdir comes after makestep in chrony.conf and the last makestep wins (chrony.conf(5)).
  local tmp
  tmp=$(mktemp "${CHRONY_CLOCK_CONF}.XXXXXX")
  cat > "${tmp}" <<'EOF'
# Managed by icpanel install.sh (installer/lib/chrony.sh); changes are overwritten.
# Step any offset over 1 s, not only during the first 3 updates.
makestep 1 -1
# Plain NTP (UDP 123) fallback next to Ubuntu's NTS pools.
pool pool.ntp.org iburst maxsources 3
server time.google.com iburst
EOF
  chmod 0644 "${tmp}"
  if cmp -s "${tmp}" "${CHRONY_CLOCK_CONF}"; then
    rm -f "${tmp}"
    systemctl enable --now chrony
  else
    mv -f "${tmp}" "${CHRONY_CLOCK_CONF}"
    systemctl enable chrony
    systemctl restart chrony
  fi
}
