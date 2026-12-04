"""Annex-A connection logs, built at query time.

Flows (NAT log lines) come from the Alog log server's ClickHouse table; every router logs there.
Each flow is then joined to radacct (same router, framed IP, half-open session window) and to the customer
snapshot valid at the flow start. Nothing is pre-joined.
"""

import ipaddress
import re
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import clickhouse_connect
from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from customers.models import CustomerVersion, Service
from radius.models import RadAcct

from .models import PortAppMap

ANNEX_A_COLUMNS = [
    "Private IP",
    "Private Port",
    "Public IP",
    "Public Port",
    "Dest IP",
    "Dest Port",
    "Protocol / App",
    "Session Start Time",
    "Session End Time",
    "Subscriber / User ID",
    "CNIC/ID",
    "Address",
    "Phone No.",
]
NOT_FOUND = "Not found"
NOT_AVAILABLE = "Not available"
PKT = ZoneInfo("Asia/Karachi")
UTC = ZoneInfo("UTC")
TIME_FORMAT = "%d-%m-%Y %H:%M:%S"
MAX_WINDOW = timedelta(hours=24)
# Seconds for one search (all routers), below gunicorn's 120 s so the user gets a clear message, not a 502.
SEARCH_TIMEOUT = 100
PROTOCOLS = ("TCP", "UDP")
LATEST_WINDOW = timedelta(hours=1)  # default screen: latest connections
LATEST_LIMIT = 500

class ComplianceError(Exception):
    """A search that cannot run (log server down, timeout, PDF unavailable); shown to the user."""


@dataclass
class Flow:
    router: str
    proto: str
    src: str
    sport: int | None
    pub: str
    pport: int | None
    dst: str
    dport: int | None
    start: datetime
    end: datetime | None  # None = "Not available"


def _ip(value):
    if not isinstance(value, str):  # ipaddress would turn an int into an address
        raise ValueError("bad ip")
    return str(ipaddress.ip_address(value)) if value else ""


def _check_port(value):
    if value is not None and (type(value) is not int or not 1 <= value <= 65535):
        raise ValueError("bad port")


@dataclass(frozen=True)
class Filters:
    """Validated Annex-A filters, all combined with AND. Only these values ever reach a ClickHouse query."""

    proto: str = ""  # "", TCP or UDP
    private_ip: str = ""
    private_port: int | None = None
    public_ip: str = ""
    public_port: int | None = None
    dest_ip: str = ""
    dest_port: int | None = None
    apps: frozenset = frozenset()  # {(protocol, dest port)} of one PortAppMap label
    unattributed: bool = False  # only flows with no radacct session ("Not found")

    def __post_init__(self):
        if self.proto not in ("", *PROTOCOLS):
            raise ValueError("bad protocol")
        for name in ("private_ip", "public_ip", "dest_ip"):
            object.__setattr__(self, name, _ip(getattr(self, name)))
        for name in ("private_port", "public_port", "dest_port"):
            _check_port(getattr(self, name))
        apps = frozenset(self.apps)
        for proto, port in apps:
            if proto not in ("tcp", "udp"):
                raise ValueError("bad app protocol")
            _check_port(port)
        object.__setattr__(self, "apps", apps)
        if type(self.unattributed) is not bool:
            raise ValueError("bad unattributed flag")

    def matches(self, f):
        """Re-check of a returned flow against the filters (the query already applied them)."""

        def ok(want, got):
            return want in ("", None) or want == got

        return (ok(self.proto, f.proto) and ok(self.private_ip, f.src) and ok(self.private_port, f.sport)
                and ok(self.dest_ip, f.dst) and ok(self.dest_port, f.dport)
                and any(ok(self.public_ip, ip) and ok(self.public_port, port)
                        for ip, port in ((f.pub, f.pport), (f.src, f.sport)))
                and (not self.apps or (f.proto.lower(), f.dport) in self.apps))


def _blank(port):
    return "" if port is None else port


def fmt_time(dt):
    return timezone.localtime(dt, PKT).strftime(TIME_FORMAT) if dt else NOT_AVAILABLE


# ---------------------------------------------------------------- log server source (Alog, ClickHouse)

CH_TIME = "%Y-%m-%d %H:%M:%S"
CH_COLUMNS = ("timestamp, protocol, private_ip, private_port, public_ip, public_port, dest_ip, dest_port, "
              "session_end_time, router_ip")


def alog_query(router, filters, start, end, limit, newest_first=True):
    """(SQL, parameters). Every value, the table name included, is a ClickHouse server-side {name:Type} bind.

    router None = every router that logged in the window (deleted or re-addressed NAS included).
    """
    if not isinstance(filters, Filters):
        raise TypeError("filters must be a validated Filters")
    params = {"db": settings.ICPANEL_CH_DATABASE, "table": settings.ICPANEL_CH_TABLE,
              "start": start.astimezone(UTC).strftime(CH_TIME), "end": end.astimezone(UTC).strftime(CH_TIME),
              "limit": int(limit) + 1}
    where = ["timestamp >= {start:DateTime('UTC')}", "timestamp <= {end:DateTime('UTC')}"]
    if router is not None:
        params["router"] = _ip(router)
        where.insert(0, "router_ip = {router:IPv4}")

    def eq(column, name, kind, value):
        params[name] = value
        return f"{column} = {{{name}:{kind}}}"

    if filters.proto:
        where.append(eq("protocol", "proto", "String", filters.proto))
    if filters.private_ip:
        where.append(eq("private_ip", "private_ip", "IPv4", filters.private_ip))
    if filters.private_port is not None:
        where.append(eq("private_port", "private_port", "UInt16", filters.private_port))
    if filters.public_ip or filters.public_port is not None:  # NAT source, or plain source (static public IP)
        nat, plain = [], []
        if filters.public_ip:
            params["public_ip"] = filters.public_ip
            nat.append("public_ip = {public_ip:IPv4}")
            plain.append("private_ip = {public_ip:IPv4}")
        if filters.public_port is not None:
            params["public_port"] = filters.public_port
            nat.append("public_port = {public_port:UInt16}")
            plain.append("private_port = {public_port:UInt16}")
        where.append(f"(({' AND '.join(nat)}) OR ({' AND '.join(plain)}))")
    if filters.dest_ip:
        where.append(eq("dest_ip", "dest_ip", "IPv4", filters.dest_ip))
    if filters.dest_port is not None:
        where.append(eq("dest_port", "dest_port", "UInt16", filters.dest_port))
    if filters.apps:
        apps = []
        for i, (proto, port) in enumerate(sorted(filters.apps)):
            apps.append(f"({eq('protocol', f'app_proto{i}', 'String', proto.upper())} AND "
                        f"{eq('dest_port', f'app_port{i}', 'UInt16', port)})")
        where.append(f"({' OR '.join(apps)})")
    order = "DESC" if newest_first else "ASC"
    # Only constant SQL and {name:Type} placeholders are joined here; user values travel in params.
    sql = (f"SELECT {CH_COLUMNS} FROM {{db:Identifier}}.{{table:Identifier}} "  # noqa: S608
           f"WHERE {' AND '.join(where)} ORDER BY timestamp {order} LIMIT {{limit:UInt32}}")
    return sql, params


def _utc(value):
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if timezone.is_naive(value) else value.astimezone(UTC)


def parse_alog_row(row):
    ts, proto, src, sport, pub, pport, dst, dport, end, router = row
    return Flow(str(router), str(proto).upper(), str(src), sport or None, str(pub), pport or None, str(dst),
                dport or None, _utc(ts), _utc(end))


def alog_flows(router, filters, start, end, limit, keep, newest_first=True, deadline=None):
    """(flows, truncated): NAT log rows of one router (None = all) from ClickHouse, filters pushed down, at most
    limit + 1 rows read. truncated counts the raw rows, before keep() drops any, so a cut-off read is never
    reported as complete."""
    if not settings.ICPANEL_CH_HOST:
        raise ComplianceError("Log server not configured (ICPANEL_CH_HOST is empty).")
    remaining = (time.monotonic() + SEARCH_TIMEOUT if deadline is None else deadline) - time.monotonic()
    if remaining <= 1:
        raise ComplianceError("Log server search timed out; narrow the time window or add filters.")
    sql, params = alog_query(router, filters, start, end, limit, newest_first)
    try:
        client = clickhouse_connect.get_client(
            host=settings.ICPANEL_CH_HOST, port=settings.ICPANEL_CH_PORT, username=settings.ICPANEL_CH_USER,
            password=settings.ICPANEL_CH_PASSWORD, connect_timeout=5, send_receive_timeout=int(remaining) + 5)
        try:
            # No per-query settings: the icpanel_ro profile is readonly=1 (ClickHouse then rejects any SET) and
            # already caps max_execution_time; the client timeout above keeps the search inside our budget.
            result = client.query(sql, parameters=params)
        finally:
            client.close()
    except Exception as exc:  # driver, network and server errors all mean "log server unavailable"
        raise ComplianceError(f"Log server query failed: {str(exc).strip()[:200]}") from exc
    flows = [parse_alog_row(row) for row in result.result_rows]
    return [f for f in flows if start <= f.start <= end and keep(f)], len(result.result_rows) > limit


# ---------------------------------------------------------------- attribution and search


class AnnexRow(list):
    """One Annex-A row in ANNEX_A_COLUMNS order; customer_pk links the subscriber cell on screen."""

    customer_pk = None


class Attributor:
    """radacct on the same router + framed IP with start <= flow < coalesce(stop, now), then the customer snapshot
    valid at the flow start. Queries are cached per (router, IP) and per customer for one search."""

    def __init__(self, lo, hi):
        self.lo, self.hi, self.now = lo, hi, timezone.now()
        self.port_map = {(p.protocol, p.port): p.label for p in PortAppMap.objects.all()}
        self.sessions, self.customers, self.versions = {}, {}, {}

    def session(self, f):
        key = (f.router, f.src)
        if key not in self.sessions:
            self.sessions[key] = list(
                RadAcct.objects.filter(nasipaddress=f.router, framedipaddress=f.src, acctstarttime__lte=self.hi)
                .filter(Q(acctstoptime__isnull=True) | Q(acctstoptime__gt=self.lo))
                .order_by("-acctstarttime")
                .only("username", "acctstarttime", "acctstoptime")
            )
        return next((s for s in self.sessions[key] if s.acctstarttime <= f.start < (s.acctstoptime or self.now)),
                    None)

    def row(self, f):
        session = self.session(f)
        snap = cid = None
        if session:
            user = session.username
            if user not in self.customers:
                self.customers[user] = (Service.objects.filter(pppoe_username=user)
                                        .values_list("customer_id", flat=True).first())
            cid = self.customers[user]
            if cid is not None:
                if cid not in self.versions:  # same half-open rule as CustomerVersion.at, one query per customer
                    self.versions[cid] = list(CustomerVersion.objects.filter(customer_id=cid).order_by("-valid_from"))
                snap = next((v.snapshot for v in self.versions[cid]
                             if v.valid_from <= f.start and (v.valid_to is None or f.start < v.valid_to)), None)
        label = self.port_map.get((f.proto.lower(), f.dport))
        app = f"{f.proto} / {label or f.dport}" if f.dport is not None else f.proto
        if session:
            subscriber = f"{snap['customer_id']} / {session.username}" if snap else session.username
        else:
            subscriber = NOT_FOUND
        row = AnnexRow([
            f.src, _blank(f.sport), f.pub, _blank(f.pport), f.dst, _blank(f.dport), app, fmt_time(f.start),
            fmt_time(f.end), subscriber,
            *((snap.get("cnic"), snap.get("address"), snap.get("mobile")) if snap else (NOT_FOUND,) * 3),
        ])
        row.customer_pk = cid
        return row


def attribute(flows):
    """Annex-A rows for flows (in the given order)."""
    if not flows:
        return []
    attributor = Attributor(min(f.start for f in flows), max(f.start for f in flows))
    return [attributor.row(f) for f in flows]


def cnic_variants(value):
    digits = re.sub(r"\D", "", value)
    return {value, digits, f"{digits[:5]}-{digits[5:12]}-{digits[12:]}"}


IDENTITY_KINDS = ("username", "customer_id", "cnic")


def resolve_ranges(identity, start, end):
    """{username|customer_id|cnic: value} (AND) -> [(router ip, framed ip, from, to)] from radacct, clipped."""
    users = None
    for kind, value in identity.items():
        if kind == "username":
            found = {value}
        elif kind == "customer_id":
            found = set(Service.objects.filter(customer__customer_id=value).values_list("pppoe_username", flat=True))
        elif kind == "cnic":
            found = set(Service.objects.filter(customer__cnic__in=cnic_variants(value))
                        .values_list("pppoe_username", flat=True))
        else:
            raise ValueError("bad identity kind")
        users = found if users is None else users & found
    sessions = (RadAcct.objects.filter(username__in=users or (), framedipaddress__isnull=False,
                                       acctstarttime__lt=end)
                .filter(Q(acctstoptime__isnull=True) | Q(acctstoptime__gt=start)))
    return [(s.nasipaddress, s.framedipaddress, max(s.acctstarttime, start), min(s.acctstoptime or end, end))
            for s in sessions]


def search(filters, start, end, *, router=None, identity=None, limit=1000, newest_first=True):
    """Return (AnnexRow list in ANNEX_A_COLUMNS order, truncated).

    router: a router IP to restrict to (default every router in the log, deleted or re-addressed NAS too: their
    old flows still count, so the target set is never limited to the current Nas table).
    identity: {username|customer_id|cnic: value}; resolved to (router, framed IP, time) ranges from radacct first.
    """
    if not isinstance(filters, Filters):
        raise TypeError("filters must be a validated Filters")
    if not timedelta(0) < end - start <= MAX_WINDOW:
        raise ComplianceError("The time window must be more than 0 and at most 24 hours.")
    if identity:
        targets = []
        for r, ip, t0, t1 in resolve_ranges(identity, start, end):
            narrowed = replace(filters, private_ip=ip)
            # router_ip is an IPv4 column; a session whose NAS is no longer configured still counts.
            if (router in (None, r) and ipaddress.ip_address(r).version == 4
                    and filters.private_ip in ("", narrowed.private_ip) and t0 < t1):
                targets.append((r, narrowed, t0, t1))
    else:
        targets = [(router, filters, start, end)]
    attributor = Attributor(start, end)
    flows, truncated = [], False
    deadline = time.monotonic() + SEARCH_TIMEOUT  # one budget for the whole search, not one per router
    for r, flt, t0, t1 in targets:
        def keep(f, flt=flt):
            return flt.matches(f) and not (flt.unattributed and attributor.session(f))

        found, cut = alog_flows(r, flt, t0, t1, limit, keep, newest_first, deadline=deadline)
        flows += found
        truncated = truncated or cut
    flows.sort(key=lambda f: f.start, reverse=newest_first)
    return [attributor.row(f) for f in flows[:limit]], truncated or len(flows) > limit
