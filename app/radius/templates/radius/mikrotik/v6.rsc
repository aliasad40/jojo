{% extends "radius/mikrotik/base.rsc" %}{% block ntp %}/system ntp client set enabled=yes primary-ntp={{ server_ip }}{% endblock %}
