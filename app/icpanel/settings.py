"""Django settings. Every value comes from the environment (/etc/icpanel/icpanel.env via systemd)."""

import os
from datetime import timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def env(name, default=None, required=False):
    value = os.environ.get(name, default)
    if required and not value:
        raise RuntimeError(f"Missing required environment variable {name}")
    return value


def env_bool(name, default=False):
    return env(name, "1" if default else "0").lower() in ("1", "true", "yes", "on")


DEBUG = env_bool("ICPANEL_DEBUG")
SECRET_KEY = env("ICPANEL_SECRET_KEY", required=True)
FERNET_KEY = env("ICPANEL_FERNET_KEY", required=True)
ALLOWED_HOSTS = [h.strip() for h in env("ICPANEL_ALLOWED_HOSTS", "localhost").split(",") if h.strip()]
# "*" lets the panel open on any address, e.g. a public IP:port NAT-forwarded to :443. That is safe here: the app
# never builds links or emails from the Host header. CSRF then relies on the same-origin check (nginx passes the
# Host with its port), so "*" is left out of the trusted origins.
CSRF_TRUSTED_ORIGINS = [f"https://{h}" for h in ALLOWED_HOSTS if h != "*"]

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "axes",
    "core",
    "customers",
    "radius",
    "billing",
    "compliance",
    "nms",
    "helpdesk",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "core.middleware.IdleTimeoutMiddleware",
    "core.middleware.TimezoneMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "axes.middleware.AxesMiddleware",
]

ROOT_URLCONF = "icpanel.urls"
WSGI_APPLICATION = "icpanel.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "core.context_processors.panel",
            ],
        },
    },
]

if env("ICPANEL_DB_ENGINE", "postgresql") == "sqlite":
    # Unit tests and local development only.
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "dev.sqlite3"}}
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": env("ICPANEL_DB_NAME", "icpanel"),
            "USER": env("ICPANEL_DB_USER", "icpanel"),
            "PASSWORD": env("ICPANEL_DB_PASSWORD", required=True),
            "HOST": env("ICPANEL_DB_HOST", "127.0.0.1"),
            "PORT": env("ICPANEL_DB_PORT", "5432"),
            "CONN_MAX_AGE": 60,
        }
    }
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

AUTHENTICATION_BACKENDS = [
    "axes.backends.AxesStandaloneBackend",
    "django.contrib.auth.backends.ModelBackend",
]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 10}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
]
LOGIN_URL = "core:login"
LOGIN_REDIRECT_URL = "nms:dashboard"
LOGOUT_REDIRECT_URL = "core:login"

# Lockout: 5 failures for one username from one IP lock that pair for 15 minutes.
AXES_FAILURE_LIMIT = 5  # per username+IP; per IP alone the same limit applies
AXES_COOLOFF_TIME = timedelta(minutes=15)
# Per username+IP, and per IP alone so one address cannot spray passwords across many usernames.
AXES_LOCKOUT_PARAMETERS = [["username", "ip_address"], "ip_address"]
AXES_RESET_ON_SUCCESS = True
AXES_CLIENT_IP_CALLABLE = "core.utils.client_ip"
AXES_LOCKOUT_TEMPLATE = "registration/locked.html"

IDLE_TIMEOUT_SECONDS = 30 * 60
SESSION_COOKIE_AGE = 12 * 60 * 60
SESSION_EXPIRE_AT_BROWSER_CLOSE = True

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Asia/Karachi"
USE_I18N = False
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = env("ICPANEL_STATIC_ROOT", str(BASE_DIR / "staticfiles"))
STATICFILES_DIRS = [BASE_DIR / "static"]
# Hashed file names (panel.3f2a….css): after an update browsers fetch the new CSS/JS instead of a cached copy.
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.ManifestStaticFilesStorage"},
}
MEDIA_URL = "/media/"
MEDIA_ROOT = env("ICPANEL_MEDIA_ROOT", str(BASE_DIR / "media"))

# Data paths (design v2, "Paths on disk").
ICPANEL_ARCHIVE_DIR = Path(env("ICPANEL_ARCHIVE_DIR", "/var/lib/icpanel/archive"))
ICPANEL_INTEGRITY_DIR = Path(env("ICPANEL_INTEGRITY_DIR", "/var/lib/icpanel/integrity"))
ICPANEL_BACKUP_DIR = Path(env("ICPANEL_BACKUP_DIR", "/var/backups/icpanel"))
# Settings > Backup > Restore: uploads land here (0700 icpanel) and the root helper moves them out before use.
ICPANEL_RESTORE_UPLOAD_DIR = Path(env("ICPANEL_RESTORE_UPLOAD_DIR", "/var/lib/icpanel/restore-upload"))
ICPANEL_RESTORE_STATE = Path("/run/icpanel-restore.state")
# Auto-update: the hourly check (icpanel-update.timer) writes update-status.json here; the apply writes its progress.
ICPANEL_STATE_DIR = Path(env("ICPANEL_STATE_DIR", "/var/lib/icpanel/state"))
ICPANEL_UPDATE_STATE = Path("/run/icpanel-update.state")
# Large uploads are written straight into that directory, so a multi-GB backup is renamed, not copied.
FILE_UPLOAD_TEMP_DIR = str(ICPANEL_RESTORE_UPLOAD_DIR) if ICPANEL_RESTORE_UPLOAD_DIR.is_dir() else None
ICPANEL_SERVER_IP = env("ICPANEL_SERVER_IP", "127.0.0.1")
ICPANEL_RETENTION_DAYS = 400

# Alog log server (ClickHouse), read-only; every router's NAT logs (Annex-A). Unset host = not configured.
ICPANEL_CH_HOST = env("ICPANEL_CH_HOST", "")
ICPANEL_CH_PORT = int(env("ICPANEL_CH_PORT", "8123"))
ICPANEL_CH_USER = env("ICPANEL_CH_USER", "default")
ICPANEL_CH_PASSWORD = env("ICPANEL_CH_PASSWORD", "")
ICPANEL_CH_DATABASE = env("ICPANEL_CH_DATABASE", "network_logs")
ICPANEL_CH_TABLE = env("ICPANEL_CH_TABLE", "nat_logs")

if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = False  # nginx redirects HTTP to HTTPS
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = 31536000 if env_bool("ICPANEL_HSTS") else 0
SESSION_COOKIE_HTTPONLY = True
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
SECURE_REFERRER_POLICY = "same-origin"

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": env("ICPANEL_LOG_LEVEL", "INFO")},
}
