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

# 3. NTP client -> panel server, and the panel's timezone
/system clock set time-zone-name={{ timezone }}
{% block ntp %}{% endblock %}

# 4. Remote logging: firewall (the Annex-A NAT lines) -> log server (Alog) UDP 514. Nothing else is sent.
:if ([:len [/system logging action find name=icpanel-alog]] = 0) do={/system logging action add name=icpanel-alog target=remote remote={{ server_ip }} remote-port=514 src-address={{ nas.ip }}} else={/system logging action set [/system logging action find name=icpanel-alog] target=remote remote={{ server_ip }} remote-port=514 src-address={{ nas.ip }}}
:if ([:len [/system logging find where action=icpanel-alog and topics~"firewall"]] = 0) do={/system logging add topics=firewall action=icpanel-alog}
# Older icpanel versions also sent system/ppp syslog (UDP 5140) and IPFIX flows (UDP 2055): remove them.
/system logging remove [find where action=icpanel]
/system logging action remove [find where name=icpanel]
/ip traffic-flow target remove [find where dst-address={{ server_ip }} and port=2055]

# 5. Annex-A: log each new NAT-ed connection of PPP subscribers only; the line includes
#    "NAT (private:port->public:port)". action=log passes the packet on, and NAT rules stay untouched.
#    The rules go before the first static rule so no earlier accept rule skips them; on an empty list they are
#    simply added.
:if ([:len [/ip firewall filter find where comment="icpanel: Annex-A log" and protocol=tcp]] = 0) do={:if ([:len [/ip firewall filter find where dynamic=no]] > 0) do={/ip firewall filter add chain=forward action=log connection-state=new connection-nat-state=srcnat in-interface=all-ppp protocol=tcp log-prefix=icnat comment="icpanel: Annex-A log" place-before=[:pick [/ip firewall filter find where dynamic=no] 0]} else={/ip firewall filter add chain=forward action=log connection-state=new connection-nat-state=srcnat in-interface=all-ppp protocol=tcp log-prefix=icnat comment="icpanel: Annex-A log"}}
:if ([:len [/ip firewall filter find where comment="icpanel: Annex-A log" and protocol=udp]] = 0) do={:if ([:len [/ip firewall filter find where dynamic=no]] > 0) do={/ip firewall filter add chain=forward action=log connection-state=new connection-nat-state=srcnat in-interface=all-ppp protocol=udp log-prefix=icnat comment="icpanel: Annex-A log" place-before=[:pick [/ip firewall filter find where dynamic=no] 0]} else={/ip firewall filter add chain=forward action=log connection-state=new connection-nat-state=srcnat in-interface=all-ppp protocol=udp log-prefix=icnat comment="icpanel: Annex-A log"}}

# 6. Read-only API user, API reachable only from the panel server
:if ([:len [/user group find name=icpanel-ro]] = 0) do={/user group add name=icpanel-ro policy=read,api}
:if ([:len [/user find name={{ nas.api_user }}]] = 0) do={/user add name={{ nas.api_user }} group=icpanel-ro password="{{ api_password }}" address={{ server_ip }}/32} else={/user set [/user find name={{ nas.api_user }}] group=icpanel-ro password="{{ api_password }}" address={{ server_ip }}/32}
{% if nas.api_tls %}# api-ssl needs a certificate: /ip service set api-ssl certificate=<name>
/ip service set api-ssl address={{ server_ip }}/32 port={{ nas.api_port }} disabled=no
{% else %}/ip service set api address={{ server_ip }}/32 port={{ nas.api_port }} disabled=no
{% endif %}
# 7. Optional: if the input chain drops traffic by default, the panel needs CoA/Disconnect (UDP 3799) and the API
#    from its server. Uncomment these and move them above any drop rule in /ip firewall filter chain=input
#    (a rule added at the end is never reached after a drop-all rule).
# /ip firewall filter add chain=input action=accept protocol=udp src-address={{ server_ip }} dst-port=3799 comment="icpanel: CoA"
# /ip firewall filter add chain=input action=accept protocol=tcp src-address={{ server_ip }} dst-port={{ nas.api_port }} comment="icpanel: API"
{% endautoescape %}
