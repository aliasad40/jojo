# shellcheck shell=bash
# Step 6: the server LAN IP is configured and static; the first router answers ping.

step_network() {
  log "Step 6/14: network check"
  local line
  line=$(ip -4 -o addr show | awk -v ip="${CFG[SERVER_IP]}" '{split($4, a, "/"); if (a[1] == ip) print}')
  [[ -n ${line} ]] || die "Server LAN IP ${CFG[SERVER_IP]} is not configured on this server"
  if [[ ${line} == *" dynamic "* ]]; then
    warn "${CFG[SERVER_IP]} comes from DHCP. Make it static in netplan: routers send RADIUS, syslog and flows to it."
  fi
  local routers
  routers=$(db_query "SELECT count(*) FROM radius_nas WHERE is_active" 2> /dev/null || echo 0)
  if [[ -z ${CFG[ROUTER_IP]} ]]; then
    # The install answer is never updated; the panel's router table is the current state.
    (( routers > 0 )) || log "No router yet: add it later in Settings > Routers"
  elif ping -c 2 -W 2 "${CFG[ROUTER_IP]}" > /dev/null 2>&1; then
    log "Router ${CFG[ROUTER_IP]} answers ping"
  else
    warn "Router ${CFG[ROUTER_IP]} does not answer ping (fine if it is not connected yet)"
  fi
}
