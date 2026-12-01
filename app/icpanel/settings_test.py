"""Test settings: SQLite unless CI sets ICPANEL_DB_ENGINE=postgresql."""

import os
import tempfile

os.environ.setdefault("ICPANEL_DB_ENGINE", "sqlite")
os.environ.setdefault("ICPANEL_SECRET_KEY", "test-only-not-secret")
os.environ.setdefault("ICPANEL_FERNET_KEY", "x2k0X0ZpZm1xQ1dNSWcwWjB4cVRvb2JqTlh0aUJ4ZzY=")
os.environ.setdefault("ICPANEL_DEBUG", "1")
_tmp = tempfile.mkdtemp(prefix="icpanel-test-")
for _name, _sub in [
    ("ICPANEL_FLOW_DIR", "flows"),
    ("ICPANEL_SYSLOG_DIR", "syslog"),
    ("ICPANEL_ARCHIVE_DIR", "archive"),
    ("ICPANEL_INTEGRITY_DIR", "integrity"),
    ("ICPANEL_BACKUP_DIR", "backups"),
    ("ICPANEL_MEDIA_ROOT", "media"),
]:
    os.environ.setdefault(_name, os.path.join(_tmp, _sub))

from .settings import *  # noqa: E402,F403

STORAGES = {**STORAGES, "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}  # noqa: F405
PASSWORD_HASHERS =["django.contrib.auth.hashers.MD5PasswordHasher"]  # fast tests only
