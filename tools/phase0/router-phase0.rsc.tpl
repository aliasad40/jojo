# icpanel Phase 0 - TEST ROUTER ONLY (RouterOS v7).
# Rendered by: sudo tools/phase0/server-phase0.sh setup <router-ip> <server-ip>
#
# Before import, on the router:
#   /system backup save name=pre-phase0
#   /export file=pre-phase0
# Then open a Safe Mode session (Ctrl+X) and run:
#   /import file-name=phase0-router.rsc
# Rollback and verify blocks: docs/phase0.md

# 1. RADIUS for PPP, pinned source address, CoA/Disconnect accepted on 3799
/radius add service=ppp address=__SERVER_IP__ secret="__SECRET__" src-address=__ROUTER_IP__ timeout=3s comment=icpanel-phase0
/radius incoming set accept=yes port=3799

# 2. PPP AAA through RADIUS, interim update every 5 minutes
/ppp aaa set use-radius=yes accounting=yes interim-update=5m

# 3. NTP client -> test VM (chrony)
/system ntp client set enabled=yes servers=__SERVER_IP__

# 4. Remote syslog -> test VM, UDP 514
/system logging action add name=icpanel-phase0 target=remote remote=__SERVER_IP__ remote-port=514 src-address=__ROUTER_IP__
/system logging add topics=system action=icpanel-phase0
/system logging add topics=ppp action=icpanel-phase0
/system logging add topics=firewall action=icpanel-phase0

# 5. Traffic Flow (IPFIX) -> test VM, UDP 2055
#    NAT fields are enabled by hand after checking "/ip traffic-flow ipfix print" (test T3).
/ip traffic-flow set enabled=yes interfaces=all active-flow-timeout=30m inactive-flow-timeout=15s
/ip traffic-flow target add dst-address=__SERVER_IP__ port=2055 version=ipfix src-address=__ROUTER_IP__

# 6. Read-only API user, API reachable only from the test VM
/user group add name=icpanel-ro policy=read,api
/user add name=icpanel group=icpanel-ro password="__API_PASSWORD__" address=__SERVER_IP__/32
/ip service set api address=__SERVER_IP__/32 disabled=no
