{% extends "radius/mikrotik/base.rsc" %}{% block ntp %}/system ntp client set enabled=yes servers={{ server_ip }}{% endblock %}
