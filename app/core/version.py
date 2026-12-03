"""Installed panel version. Single source of truth: the VERSION file at the install root
(/opt/icpanel/VERSION on a server, the repo root in dev), shipped by the installer."""

from pathlib import Path

from django.conf import settings

_DEFAULT = "0.0.0-unknown"


def current_version():
    try:
        return (Path(settings.BASE_DIR).parent / "VERSION").read_text(encoding="utf-8").strip() or _DEFAULT
    except OSError:
        return _DEFAULT
