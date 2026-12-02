# shellcheck shell=bash
# Step 8: nfcapd collector unit. Its per-router sources (/etc/icpanel/nfcapd.sources) are written by
# icpanel-nas-sync, which also enables and starts it (step 13), or disables it while no router is active
# (with no source nfcapd exits at once and Restart= would loop). Only the retention job deletes flow files.

step_nfcapd() {
  log "Step 8/15: nfcapd (IPFIX on UDP 2055)"
  [[ -f ${ICPANEL_ETC}/nfcapd.sources ]] || install -m 0644 -o root -g root /dev/null "${ICPANEL_ETC}/nfcapd.sources"
  install_units icpanel-nfcapd.service
  # A changed unit takes effect now if nfcapd is running; enabling is left to icpanel-nas-sync.
  if (( RENDER_CHANGED )); then systemctl try-restart icpanel-nfcapd.service; fi
}
