"""Audit trail helper. Every create, update, delete, login, export and compliance search calls audit()."""

import json

from django.forms.models import model_to_dict

from core.models import AuditLog
from core.utils import client_ip

# "_enc" and "webhook" cover encrypted fields (e.g. discord_webhook_enc): ciphertext must not reach the log either.
SECRET_MARKERS = ("password", "secret", "token", "key", "webhook", "_enc")


def mask(data):
    if isinstance(data, dict):
        return {k: ("***" if any(m in k.lower() for m in SECRET_MARKERS) else mask(v)) for k, v in data.items()}
    if isinstance(data, list):
        return [mask(v) for v in data]
    return data


def snapshot(obj, fields=None):
    """JSON-safe dict of a model's editable fields for before/after (FK = pk; Decimal, dates and files as text)."""
    return json.loads(json.dumps(model_to_dict(obj, fields=fields), default=str))


def audit(request, action, obj=None, before=None, after=None, user=None, object_type="", object_id=""):
    """Write one audit row. `request` may be None for jobs; then pass `user` (or leave it empty for system)."""
    request_user = getattr(request, "user", None)
    if user is None and request_user is not None and request_user.is_authenticated:
        user = request_user
    if obj is not None:
        object_type = object_type or obj._meta.label
        object_id = object_id or str(obj.pk)
    return AuditLog.objects.create(
        user=user,
        username=user.get_username() if user else ("anonymous" if request is not None else "system"),
        action=action,
        object_type=object_type,
        object_id=str(object_id),
        before=mask(before),
        after=mask(after),
        ip=client_ip(request) if request is not None else None,
    )
