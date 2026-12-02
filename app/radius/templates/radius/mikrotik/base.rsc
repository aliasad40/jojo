{% autoescape off %}# icpanel MikroTik script for router {{ nas.name }} ({{ nas.ip }}), RouterOS v{{ nas.routeros_version }}
# Contains the RADIUS secret and API password: keep this file private.
#
# Before import, on the router:
#   /system backup save name=pre-icpanel
#   /export file=pre-icpanel
# Then open a Safe Mode session (Ctrl+X) and run:
#   /import file-name=icpanel-{{ nas.name }}.rsc
# Not touched: PPPoE servers, IP pools, PPP profiles, NAT actions.
# Safe to import again: every entry is found by name/comment and updated or added once.

# 1. RADIUS for PPP, pinned source address, CoA/Disconnect accepted on 3799
:if ([:len [/radius find comment=icpanel]] = 0) do={/radius add service=ppp address={{ server_ip }} secret="{{ nas.radius_secret }}" src-address={{ nas.ip }} timeout=3s comment=icpanel} else={/radius set [/radius find comment=icpanel] service=ppp address={{ server_ip }} secret="{{ nas.radius_secret }}" src-address={{ nas.ip }} timeout=3s}
/radius incoming set accept=yes port=3799

# 2. PPP AAA through RADIUS, interim update every 5 minutes
/ppp aaa set use-radius=yes accounting=yes interim-update=5m

# 3. NTP client -> panel server
{% block ntp %}{% endblock %}

# 4. Remote logging: firewall -> log server (Alog) UDP 514; system and ppp -> panel Router Logs UDP 5140
:if ([:len [/system logging action find name=icpanel-alog]] = 0) do={/system logging action add name=icpanel-alog target=remote remote={{ server_ip }} remote-port=514 src-address={{ nas.ip }}} else={/system logging action set [/system logging action find name=icpanel-alog] target=remote remote={{ server_ip }} remote-port=514 src-address={{ nas.ip }}}
:if ([:len [/system logging action find name=icpanel]] = 0) do={/system logging action add name=icpanel target=remote remote={{ server_ip }} remote-port=5140 src-address={{ nas.ip }}} else={/system logging action set [/system logging action find name=icpanel] target=remote remote={{ server_ip }} remote-port=5140 src-address={{ nas.ip }}}
:if ([:len [/system logging find where action=icpanel-alog and topics~"firewall"]] = 0) do={/system logging add topics=firewall action=icpanel-alog}
:if ([:len [/system logging find where action=icpanel and topics~"system"]] = 0) do={/system logging add topics=system action=icpanel}
:if ([:len [/system logging find where action=icpanel and topics~"ppp"]] = 0) do={/system logging add topics=ppp action=icpanel}
{% if nas.annex_a_source == "syslog" %}:if ([:len [/system logging find where action=icpanel and topics~"firewall"]] = 0) do={/system logging add topics=firewall action=icpanel}
{% endif %}{% if nas.annex_a_source == "alog" or nas.annex_a_source == "syslog" %}
# 5. Annex-A source: {{ nas.annex_a_source }}. Log each new NAT-ed connection of PPP subscribers only; the line includes
#    "NAT (private:port->public:port)". action=log passes the packet on, and NAT rules stay untouched.
#    The rules go before the first static rule so no earlier accept rule skips them; on an empty list they are
#    simply added.
:if ([:len [/ip firewall filter find where comment="icpanel: Annex-A log" and protocol=tcp]] = 0) do={:if ([:len [/ip firewall filter find where dynamic=no]] > 0) do={/ip firewall filter add chain=forward action=log connection-state=new connection-nat-state=srcnat in-interface=all-ppp protocol=tcp log-prefix=icnat comment="icpanel: Annex-A log" place-before=[:pick [/ip firewall filter find where dynamic=no] 0]} else={/ip firewall filter add chain=forward action=log connection-state=new connection-nat-state=srcnat in-interface=all-ppp protocol=tcp log-prefix=icnat comment="icpanel: Annex-A log"}}
:if ([:len [/ip firewall filter find where comment="icpanel: Annex-A log" and protocol=udp]] = 0) do={:if ([:len [/ip firewall filter find where dynamic=no]] > 0) do={/ip firewall filter add chain=forward action=log connection-state=new connection-nat-state=srcnat in-interface=all-ppp protocol=udp log-prefix=icnat comment="icpanel: Annex-A log" place-before=[:pick [/ip firewall filter find where dynamic=no] 0]} else={/ip firewall filter add chain=forward action=log connection-state=new connection-nat-state=srcnat in-interface=all-ppp protocol=udp log-prefix=icnat comment="icpanel: Annex-A log"}}
{% elif nas.annex_a_source == "ipfix" %}
# 5. Annex-A source: IPFIX flows -> panel server, UDP 2055
/ip traffic-flow set enabled=yes interfaces=all active-flow-timeout=30m inactive-flow-timeout=15s
:if ([:len [/ip traffic-flow target find where dst-address={{ server_ip }} and port=2055]] = 0) do={/ip traffic-flow target add dst-address={{ server_ip }} port=2055 version=ipfix src-address={{ nas.ip }}}
# Enable every IPFIX field whose name starts with "nat-" (names as recorded in Phase 0, test T3):
#   /ip traffic-flow ipfix print
{% endif %}
# 6. Read-only API user, API reachable only from the panel server
:if ([:len [/user group find name=icpanel-ro]] = 0) do={/user group add name=icpanel-ro policy=read,api}
:if ([:len [/user find name={{ nas.api_user }}]] = 0) do={/user add name={{ nas.api_user }} group=icpanel-ro password="{{ api_password }}" address={{ server_ip }}/32} else={/user set [/user find name={{ nas.api_user }}] group=icpanel-ro password="{{ api_password }}" address={{ server_ip }}/32}
{% if nas.api_tls %}# api-ssl needs a certificate: /ip service set api-ssl certificate=<name>
/ip service set api-ssl address={{ server_ip }}/32 port={{ nas.api_port }} disabled=no
{% else %}/ip service set api address={{ server_ip }}/32 port={{ nas.api_port }} disabled=no
{% endif %}{% endautoescape %}
