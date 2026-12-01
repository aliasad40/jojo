# Phase 0: spike on a test MikroTik

Goal: prove on real hardware the four things the design depends on, before any panel code is written. Fill in every **Result** line. The **Decision** section at the end is the Phase 0 gate.

The panel supports RouterOS v6 (6.49+) and v7, so run the kit once on a v7 router and once on a v6 router, and fill in a copy of the result lines for each. The `.rsc` template is written in v7 syntax; on v6, replace the NTP line with `/system ntp client set enabled=yes primary-ntp=<server-ip>`. If a v6 command is rejected, note the exact error under T1.

**Lab:** one test MikroTik (RouterOS v6 or v7; CHR needs a trial licence for the speed test, because the free CHR is limited to 1 Mbps) and one fresh Ubuntu 26.04 VM on the same LAN. Never run this on a production router or server.

| Item | Value |
| --- | --- |
| RouterOS version (`/system resource print`) | |
| Router model / CHR | |
| nfdump version (`nfdump -V`) | |
| FreeRADIUS version (`freeradius -v`) | |
| Router IP / server IP | |

## 1. Server side

```bash
sudo tools/phase0/server-phase0.sh setup <router-ip> <server-ip>
```

This installs FreeRADIUS, nfdump and chrony, adds the router as a RADIUS client, creates the test user `phase0` (password `Phase0-Test-1`, 10M/10M), starts nfcapd on UDP 2055 and rsyslog on UDP 514, and writes `/root/phase0-router.rsc` with a random RADIUS secret and API password.

## 2. Router side

**Lockout guard:** take a backup first, and import from a Safe Mode session (Ctrl+X). If the session drops, Safe Mode rolls the changes back.

```
/system backup save name=pre-phase0
/export file=pre-phase0
```

Copy `/root/phase0-router.rsc` to the router (Winbox Files, or `scp`), then:

```
/import file-name=phase0-router.rsc
```

### Lab PPPoE server (only if the test router has none)

Replace `ether3` (subscriber side) and `ether1` (upstream) with your lab ports. `only-one=yes` stops the same user logging in twice on this router.

```
/ip pool add name=phase0-pool ranges=100.64.0.10-100.64.0.50 comment=icpanel-phase0
/ppp profile add name=phase0 local-address=100.64.0.1 remote-address=phase0-pool only-one=yes comment=icpanel-phase0
/interface pppoe-server server add service-name=phase0 interface=ether3 default-profile=phase0 authentication=pap,chap,mschap2 one-session-per-host=yes disabled=no
/ip firewall nat add chain=srcnat src-address=100.64.0.0/24 out-interface=ether1 action=masquerade comment=icpanel-phase0
```

### Verify

```
/radius print detail
/radius monitor 0
/ppp aaa print
/system ntp client print
/system logging action print where name=icpanel-phase0
/ip traffic-flow print
/ip traffic-flow target print
/ip traffic-flow ipfix print
/user print where name=icpanel
/ip service print where name~"api"
```

Good output: the RADIUS entry shows the server IP and `src-address`; `/ppp aaa` shows `use-radius: yes`, `accounting: yes`, `interim-update: 5m`; traffic-flow is enabled with one IPFIX target.

### Rollback

Full restore (the router reboots):

```
/system backup load name=pre-phase0
```

Or remove only the phase0 items:

```
/radius remove [find comment=icpanel-phase0]
/radius incoming set accept=no
/ppp aaa set use-radius=no accounting=no
/system logging remove [find action=icpanel-phase0]
/system logging action remove [find name=icpanel-phase0]
/ip traffic-flow target remove [find dst-address=<server-ip>]
/ip traffic-flow set enabled=no
/user remove [find name=icpanel]
/user group remove [find name=icpanel-ro]
/interface pppoe-server server remove [find service-name=phase0]
/ppp profile remove [find comment=icpanel-phase0]
/ip pool remove [find comment=icpanel-phase0]
/ip firewall nat remove [find comment=icpanel-phase0]
```

Then restore the NTP servers and API service address from `pre-phase0.rsc`. On the server: `sudo tools/phase0/server-phase0.sh cleanup`.

## 3. Tests

### T1. PPPoE login through RADIUS at package speed

Log in from a test client as `phase0`. On the router: `/ppp active print detail`. On the server: `sudo tools/phase0/server-phase0.sh acct` (look for `Acct-Status-Type = Start`, then `Interim-Update` after 5 minutes). Run a speed test from the client.

- Result (login OK, measured speed, interim seen after ~5 min):
- Does the router send `Message-Authenticator`? (FreeRADIUS `-X` debug output; BlastRADIUS hardening for production):

### T2. CoA speed change and Disconnect

```bash
sudo tools/phase0/server-phase0.sh coa 5M/5M      # expect CoA-ACK, speed drops without reconnect
sudo tools/phase0/server-phase0.sh disconnect     # expect Disconnect-ACK, session drops
```

- Result (CoA-ACK? new speed measured? Disconnect-ACK? time to drop):
- Does Disconnect work with User-Name alone, or does it need Acct-Session-Id?

### T3. IPFIX NAT fields

On the router, list the IPFIX fields and enable every field whose name starts with `nat-`. Record the exact names:

```
/ip traffic-flow ipfix print
```

Browse from the client, wait 5 minutes for the first file, then:

```bash
sudo tools/phase0/server-phase0.sh flows
```

The raw record must contain the post-NAT (translated) source address and port. In the formatted output, the `%xsa %xsp` columns must hold the public IP and port, not zeros. If nfdump rejects a format token, check `man nfdump` for the installed version's names.

- RouterOS NAT field names enabled:
- Raw record shows NAT source address and port? (yes/no, field names as nfdump prints them):
- One sample line (private ip:port, public ip:port, dest ip:port):

### T4. Exporter identity

The design keeps one flow directory per router, keyed by the router IP. The `%ra` column (or the raw record's exporter/ident field) must show the router's `src-address`.

- Result:

### T5. Flow volume per user

Leave one active test user browsing normally for 24 hours, then:

```bash
sudo tools/phase0/server-phase0.sh stats
```

- Flows per user per day:
- Disk per user per day (compressed):
- Projection for 200 users × 400 days:

### T6. Syslog

```bash
sudo tools/phase0/server-phase0.sh syslog
```

- Result (PPP login/logout lines arrive; sender is the router IP):

### T7. NTP and the API

- Router syncs to the server (`/system ntp client print` shows synchronized):
- Exact field names for NTP sync state and offset (needed for the "Router clock" alert):
- Read-only API login from the server works on 8728 (and 8729 if TLS is configured):

### T8. Connection logging line (syslog Annex-A source)

Used by v6 routers by default, and by v7 if T3 fails. On the router (Safe Mode), log new NAT-ed PPP connections; NAT rules are not touched:

```
/ip firewall filter add chain=forward action=log connection-state=new connection-nat-state=srcnat in-interface=all-ppp protocol=tcp log-prefix=icnat comment="icpanel: Annex-A log" place-before=0
/ip firewall filter add chain=forward action=log connection-state=new connection-nat-state=srcnat in-interface=all-ppp protocol=udp log-prefix=icnat comment="icpanel: Annex-A log" place-before=0
```

Browse from the client, then `sudo tools/phase0/server-phase0.sh syslog`. Paste one TCP line and one UDP line exactly as received.

Confirmed on a production RouterOS v7 router (Dec 2026, rule without the prefix):
`forward: in:<pppoe-6raheemgaz49a> out:vlan2433-shahzad, connection-state:new,snat proto UDP, 10.31.16.65:55963->34.18.132.255:15055, NAT (10.31.16.65:55963->103.73.100.109:55963)->34.18.132.255:15055, len 33`.
The parser needs the `icnat` prefix, so lines without it are ignored.

- v7 TCP line:
- v6 TCP and UDP lines:
- Rollback: `/ip firewall filter remove [find comment="icpanel: Annex-A log"]`

## 4. Decision (Phase 0 gate)

| Question | Answer |
| --- | --- |
| Annex-A source on v7 | IPFIX with NAT fields / syslog fallback (Session End Time = "Not available") |
| Annex-A source on v6 | IPFIX with NAT fields / syslog (expected) |
| Srcnat log line matches the parser (v6, v7) | |
| Per-router flow directories via nfcapd `-n` | yes / no (alternative): |
| Disconnect attributes | User-Name only / User-Name + Acct-Session-Id |
| Script command changes needed in `deploy/mikrotik` | |
| Disk budget per user per day | |
