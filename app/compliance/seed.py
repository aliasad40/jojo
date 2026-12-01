from .models import PortAppMap

PORT_MAP = [
    ("tcp", 80, "HTTP"),
    ("tcp", 443, "HTTPS"),
    ("udp", 443, "QUIC"),
    ("udp", 53, "DNS"),
    ("tcp", 53, "DNS"),
    ("tcp", 25, "SMTP"),
    ("tcp", 22, "SSH"),
    ("tcp", 21, "FTP"),
    ("udp", 123, "NTP"),
    ("tcp", 993, "IMAPS"),
]


def seed_port_map():
    """Idempotent; labels edited later in Settings are kept."""
    for protocol, port, label in PORT_MAP:
        PortAppMap.objects.get_or_create(protocol=protocol, port=port, defaults={"label": label})
