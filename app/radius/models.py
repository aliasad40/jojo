"""Routers and the FreeRADIUS tables.

Django owns the FreeRADIUS tables (radcheck, radreply, radacct, radpostauth) through migrations, with the
standard FreeRADIUS column names, so deploy/freeradius/queries.conf must match the fields below.
Only the app writes radcheck/radreply; only FreeRADIUS and the session-hygiene job write radacct.
"""

from django.db import models

from core.crypto import decrypt, encrypt


class Nas(models.Model):
    VERSIONS = [(6, "RouterOS v6"), (7, "RouterOS v7")]
    SOURCE_IPFIX = "ipfix"
    SOURCE_SYSLOG = "syslog"
    SOURCE_ALOG = "alog"
    ANNEX_A_SOURCES = [
        (SOURCE_ALOG, "Log server (Alog)"), (SOURCE_IPFIX, "IPFIX flows"), (SOURCE_SYSLOG, "Syslog srcnat logging"),
    ]

    name = models.CharField(max_length=40, unique=True)
    ip = models.GenericIPAddressField(protocol="IPv4", unique=True, help_text="Static LAN IP facing the server")
    routeros_version = models.PositiveSmallIntegerField(choices=VERSIONS, default=7)
    annex_a_source = models.CharField(max_length=10, choices=ANNEX_A_SOURCES, blank=True)
    radius_secret = models.CharField(max_length=64)
    api_user = models.CharField(max_length=40, default="icpanel")
    api_password_enc = models.TextField(blank=True)
    api_port = models.PositiveIntegerField(default=8728)
    api_tls = models.BooleanField(default=False)
    monitored_interfaces = models.CharField(max_length=200, blank=True, help_text="Comma-separated names")
    location = models.CharField(max_length=120, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "router"

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.annex_a_source:
            self.annex_a_source = self.SOURCE_ALOG
        super().save(*args, **kwargs)

    @property
    def api_password(self):
        return decrypt(self.api_password_enc)

    @api_password.setter
    def api_password(self, value):
        self.api_password_enc = encrypt(value)

    @property
    def interface_list(self):
        return [i.strip() for i in self.monitored_interfaces.split(",") if i.strip()]


class RadCheck(models.Model):
    username = models.CharField(max_length=64, db_index=True)
    attribute = models.CharField(max_length=64)
    op = models.CharField(max_length=2, default=":=")
    value = models.CharField(max_length=253)

    class Meta:
        db_table = "radcheck"


class RadReply(models.Model):
    username = models.CharField(max_length=64, db_index=True)
    attribute = models.CharField(max_length=64)
    op = models.CharField(max_length=2, default="=")
    value = models.CharField(max_length=253)

    class Meta:
        db_table = "radreply"


class RadAcct(models.Model):
    radacctid = models.BigAutoField(primary_key=True)
    acctsessionid = models.CharField(max_length=64)
    acctuniqueid = models.CharField(max_length=32, unique=True)
    username = models.CharField(max_length=253, db_index=True)
    realm = models.CharField(max_length=64, blank=True, default="")
    nasipaddress = models.GenericIPAddressField()
    nasportid = models.CharField(max_length=32, blank=True, default="")
    nasporttype = models.CharField(max_length=32, blank=True, default="")
    acctstarttime = models.DateTimeField(null=True, db_index=True)
    acctupdatetime = models.DateTimeField(null=True)
    acctstoptime = models.DateTimeField(null=True, db_index=True)
    acctinterval = models.BigIntegerField(null=True)
    acctsessiontime = models.BigIntegerField(null=True)
    acctauthentic = models.CharField(max_length=32, blank=True, default="")
    connectinfo_start = models.CharField(max_length=50, blank=True, default="")
    connectinfo_stop = models.CharField(max_length=50, blank=True, default="")
    acctinputoctets = models.BigIntegerField(null=True)
    acctoutputoctets = models.BigIntegerField(null=True)
    calledstationid = models.CharField(max_length=50, blank=True, default="")
    callingstationid = models.CharField(max_length=50, blank=True, default="")
    acctterminatecause = models.CharField(max_length=32, blank=True, default="")
    servicetype = models.CharField(max_length=32, blank=True, default="")
    framedprotocol = models.CharField(max_length=32, blank=True, default="")
    framedipaddress = models.GenericIPAddressField(null=True)

    class Meta:
        db_table = "radacct"
        indexes = [
            models.Index(fields=["nasipaddress", "framedipaddress", "acctstarttime"], name="radacct_nas_ip_start"),
            models.Index(fields=["username", "acctstoptime"], name="radacct_user_open"),
        ]

    @property
    def is_open(self):
        return self.acctstoptime is None


class RadPostAuth(models.Model):
    username = models.CharField(max_length=253)
    passwd = models.CharField(max_length=128, db_column="pass", blank=True)
    reply = models.CharField(max_length=32)
    authdate = models.DateTimeField(db_index=True)
    class_attr = models.CharField(max_length=253, db_column="class", blank=True, default="")

    class Meta:
        db_table = "radpostauth"
