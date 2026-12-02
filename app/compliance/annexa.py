"""Annex-A connection logs, built at query time.

Flows come from the Alog log server's ClickHouse table (annex_a_source=alog), nfdump (ipfix) or the srcnat
syslog lines (syslog).
Each flow is then joined to radacct (same router, framed IP, half-open session window) and to the customer
snapshot valid at the flow start. Nothing is pre-joined.
"""

import gzip
import ipaddress
import os
import re
import subprocess
import time
from collections import deque
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import clickhouse_connect
from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from customers.models import CustomerVersion, Service
from radius.models import Nas, RadAcct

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
MERGE_GAP = timedelta(minutes=30, seconds=60)  # router active timeout (30 min) + 60 s
# Seconds for all nfdump runs of one search, below gunicorn's 120 s so the user gets a clear message, not a 502.
NFDUMP_TIMEOUT = 100
PROTOCOLS = ("TCP", "UDP")
LATEST_WINDOW = timedelta(hours=1)  # default screen: latest connections
LATEST_LIMIT = 500
FILE_SLACK = MERGE_GAP + timedelta(minutes=10)  # active timeout + one 5-minute rotation + margin
CLOCK_SLACK = timedelta(minutes=5)  # router vs server clock

# Phase 0 confirms these against the installed nfdump: the output tokens (start, end, proto, src ip, src port,
# NAT src ip, NAT src port, dst ip, dst port; comma separated) and the filter keywords for the post-NAT source.
NFDUMP_FORMAT = "fmt:%ts,%te,%pr,%sa,%sp,%xsa,%xsp,%da,%dp"
NFDUMP_NAT_IP = "src xip"
NFDUMP_NAT_PORT = "src xport"

# MikroTik connection log line with prefix icnat (forward-chain PPP log rule, or log=yes on srcnat), v6 and v7.
# <recv RFC3339> ... icnat srcnat: in:<pppoe-user> out:ether1, ..., proto TCP (SYN), a:p->d:p, NAT (a:p->pub:p)->d:p
_IP4 = r"\d{1,3}(?:\.\d{1,3}){3}"
SRCNAT_RE = re.compile(
    rf"^(?P<recv>\S+)\s.*?icnat.*?\bin:(?P<iface>[^\s,]+).*?"
    rf"proto (?P<proto>\w+)(?: \([^)]*\))?,\s*"
    rf"(?P<src>{_IP4})(?::(?P<sport>\d+))?->(?P<dst>{_IP4})(?::(?P<dport>\d+))?,\s*"
    rf"NAT \({_IP4}(?::\d+)?->(?P<pub>{_IP4})(?::(?P<pport>\d+))?\)"
)


class ComplianceError(Exception):
    """A search that cannot run (nfdump missing, log server down, timeout, PDF unavailable); shown to the user."""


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
    end: datetime | None  # None = "Not available" (syslog source)


def _ip(value):
    if not isinstance(value, str):  # ipaddress would turn an int into an address
        raise ValueError("bad ip")
    return str(ipaddress.ip_address(value)) if value else ""


def _check_port(value):
    if value is not None and (type(value) is not int or not 1 <= value <= 65535):
        raise ValueError("bad port")


@dataclass(frozen=True)
class Filters:
    """Validated Annex-A filters, all combined with AND. Only these values ever reach an nfdump filter."""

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

    def nfdump_filter(self):
        parts = []
        if self.proto:
            parts.append(f"proto {self.proto.lower()}")
        if self.private_ip:
            parts.append(f"src ip {self.private_ip}")
        if self.private_port is not None:
            parts.append(f"src port {self.private_port}")
        if self.public_ip or self.public_port is not None:  # NAT source, or plain source (static public IP)
            plain, nat = [], []
            if self.public_ip:
                plain.append(f"src ip {self.public_ip}")
                nat.append(f"{NFDUMP_NAT_IP} {self.public_ip}")
            if self.public_port is not None:
                plain.append(f"src port {self.public_port}")
                nat.append(f"{NFDUMP_NAT_PORT} {self.public_port}")
            parts.append(f"(({' and '.join(plain)}) or ({' and '.join(nat)}))")
        if self.dest_ip:
            parts.append(f"dst ip {self.dest_ip}")
        if self.dest_port is not None:
            parts.append(f"dst port {self.dest_port}")
        if self.apps:
            parts.append("(" + " or ".join(f"(proto {p} and dst port {n})" for p, n in sorted(self.apps)) + ")")
        return " and ".join(parts) or "any"

    def matches(self, f):
        """Python side of nfdump_filter: syslog routers, and a re-check of nfdump output."""

        def ok(want, got):
            return want in ("", None) or want == got

        return (ok(self.proto, f.proto) and ok(self.private_ip, f.src) and ok(self.private_port, f.sport)
                and ok(self.dest_ip, f.dst) and ok(self.dest_port, f.dport)
                and any(ok(self.public_ip, ip) and ok(self.public_port, port)
                        for ip, port in ((f.pub, f.pport), (f.src, f.sport)))
                and (not self.apps or (f.proto.lower(), f.dport) in self.apps))


def _port(value):
    return int(value) if value and value.isdigit() else None


def _blank(port):
    return "" if port is None else port


def fmt_time(dt):
    return timezone.localtime(dt, PKT).strftime(TIME_FORMAT) if dt else NOT_AVAILABLE


# ---------------------------------------------------------------- flow source (nfdump)


def nfdump_argv(path, start, end, filters, limit):
    if not isinstance(filters, Filters):
        raise TypeError("filters must be a validated Filters")
    window = "-".join(timezone.localtime(t, PKT).strftime("%Y/%m/%d.%H:%M:%S") for t in (start, end))
    return ["nfdump", "-r", str(path), "-t", window, "-q", "-c", str(int(limit)), "-o", NFDUMP_FORMAT,
            filters.nfdump_filter()]


def run_nfdump(argv, timeout=NFDUMP_TIMEOUT):
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False,
                              env={**os.environ, "TZ": "Asia/Karachi"})
    except FileNotFoundError as exc:
        raise ComplianceError("nfdump is not installed on this server.") from exc
    except subprocess.TimeoutExpired as exc:
        raise ComplianceError("nfdump timed out; narrow the time window or add filters.") from exc
    if proc.returncode != 0:
        raise ComplianceError(f"nfdump failed: {proc.stderr.strip()[:200]}")
    return proc.stdout


def parse_nfdump(text, router):
    flows = []
    for line in text.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) != 9:
            continue
        ts, te, proto, sa, sp, xsa, xsp, da, dp = parts
        try:
            start = datetime.fromisoformat(ts).replace(tzinfo=PKT)  # nfdump runs with TZ=Asia/Karachi
            end = datetime.fromisoformat(te).replace(tzinfo=PKT)
            src, dst = str(ipaddress.ip_address(sa)), str(ipaddress.ip_address(da))
            nat_ip = str(ipaddress.ip_address(xsa)) if xsa else ""
        except ValueError:
            continue
        sport, nat_port = _port(sp), _port(xsp)
        has_nat = nat_ip not in ("", "0.0.0.0", "::") and nat_port  # noqa: S104 - "no NAT" marker, not a bind
        flows.append(Flow(router, proto.upper(), src, sport, nat_ip if has_nat else src,
                          nat_port if has_nat else sport, dst, _port(dp), start, end))
    return flows


def merge_split(flows):
    """Join records of one connection that the router split at its active timeout."""

    def key(f):
        return (f.router, f.proto, f.src, f.sport, f.dst, f.dport)

    merged = []
    for f in sorted(flows, key=lambda f: (key(f), f.start)):
        last = merged[-1] if merged else None
        if last and key(last) == key(f) and f.start - last.end < MERGE_GAP:
            last.end = max(last.end, f.end)
        else:
            merged.append(replace(f))
    return merged


def flow_files(router, start, end):
    """nfcapd files that can hold flows starting in [start, end], newest first by close time (mtime).

    A flow is exported at the latest one active timeout after it starts, into the file open at that moment, so
    only files closed between start and end + FILE_SLACK are read. For the latest view that is the last hour's
    twelve 5-minute files. (Files restored with fresh mtimes are queried offline, see the archive README.)
    """
    base = settings.ICPANEL_FLOW_DIR / router
    last = end + FILE_SLACK
    lo, hi = (start - CLOCK_SLACK).timestamp(), last.timestamp()
    # nfcapd -S 1 day directories are named in the server's local time: look at both PKT and UTC dates.
    days = {t.astimezone(tz).date() for t in (start, end, last) for tz in (PKT, UTC)}
    found = []
    for day in days:
        directory = base / f"{day:%Y/%m/%d}"
        if directory.is_dir():
            for path in directory.glob("nfcapd.*"):
                mtime = path.stat().st_mtime
                if "current" not in path.name and lo <= mtime <= hi:
                    found.append((mtime, path.name, path))
    return [path for *_, path in sorted(found, reverse=True)]


def nfdump_flows(router, filters, start, end, limit, keep, newest_first=True, deadline=None):
    """Read the window's files one at a time (newest first by default) and stop once more than limit flows match.

    shortcut: ordering is by file, so a long flow in an older file can start later than the cut; fine for a
    24 h compliance window, upgrade to a full read + sort if exact top-N by start time is ever required.
    """
    files = flow_files(router, start, end)
    if not newest_first:
        files.reverse()
    deadline = deadline or time.monotonic() + NFDUMP_TIMEOUT
    flows = []
    for path in files:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ComplianceError("nfdump timed out; narrow the time window or add filters.")
        text = run_nfdump(nfdump_argv(path, start, end, filters, limit + 1), timeout=remaining)
        flows += [f for f in parse_nfdump(text, router) if start <= f.start <= end and keep(f)]
        if len(flows) > limit:
            break
    return merge_split(flows)


# ---------------------------------------------------------------- syslog source (srcnat logging)


def parse_srcnat(line, router):
    m = SRCNAT_RE.search(line)
    if not m:
        return None
    try:
        recv = datetime.fromisoformat(m["recv"])
    except ValueError:
        return None
    if timezone.is_naive(recv):
        recv = recv.replace(tzinfo=PKT)
    return Flow(router, m["proto"].upper(), m["src"], _port(m["sport"]), m["pub"], _port(m["pport"]),
                m["dst"], _port(m["dport"]), recv, None)


def open_log(path):
    """Open a router day log, plain or gzipped (after integrity_run), as text; None if absent."""
    if path.exists():
        return open(path, encoding="utf-8", errors="replace")  # caller closes
    gz = path.with_name(path.name + ".gz")
    if gz.exists():
        return gzip.open(gz, "rt", encoding="utf-8", errors="replace")
    return None


def reverse_lines(path, block=1 << 16):
    """Lines of a plain text file, last line first, read backwards in blocks (today's log is still growing)."""
    with open(path, "rb") as fh:
        pos = fh.seek(0, os.SEEK_END)
        tail = b""
        while pos > 0:
            step = min(block, pos)
            pos -= step
            fh.seek(pos)
            lines = (fh.read(step) + tail).split(b"\n")
            tail = lines.pop(0)
            for line in reversed(lines):
                if line.rstrip(b"\r"):
                    yield line.rstrip(b"\r").decode("utf-8", "replace")
        if tail.rstrip(b"\r"):
            yield tail.rstrip(b"\r").decode("utf-8", "replace")


MAX_LOG_LINE = 2048  # a MikroTik connection log line is ~300 chars; longer lines are noise or abuse (regex cost)


def _srcnat_flows(lines, router):
    for line in lines:
        if len(line) <= MAX_LOG_LINE and "icnat" in line:
            f = parse_srcnat(line, router)
            if f:
                yield f


def syslog_flows(router, filters, start, end, limit, keep, newest_first=True):
    """srcnat log flows in [start, end]. Newest first reads a plain (today's) file backwards and stops early;
    a gzipped day is read forwards keeping only its newest matches. Lines are in receive-time order."""
    day, last = timezone.localtime(start, PKT).date(), timezone.localtime(end, PKT).date()
    days = []
    while day <= last:
        days.append(day)
        day += timedelta(days=1)
    if newest_first:
        days.reverse()
    flows = []
    for day in days:
        need = limit + 1 - len(flows)
        if need <= 0:
            break
        path = settings.ICPANEL_SYSLOG_DIR / router / f"{day}.log"
        if newest_first and path.exists():
            for f in _srcnat_flows(reverse_lines(path), router):
                if f.start < start:
                    break
                if f.start <= end and keep(f):
                    flows.append(f)
                    if len(flows) > limit:
                        break
            continue
        fh = open_log(path)
        if fh is None:
            continue
        kept = deque(maxlen=need)
        with fh:
            for f in _srcnat_flows(fh, router):
                if f.start > end:
                    break
                if f.start >= start and keep(f):
                    kept.append(f)
                    if not newest_first and len(kept) >= need:
                        break
        flows += reversed(kept) if newest_first else kept
    return flows


# ---------------------------------------------------------------- log server source (Alog, ClickHouse)

CH_TIME = "%Y-%m-%d %H:%M:%S"
CH_COLUMNS = ("timestamp, protocol, private_ip, private_port, public_ip, public_port, dest_ip, dest_port, "
              "session_end_time")


def alog_query(router, filters, start, end, limit, newest_first=True):
    """(SQL, parameters). Every value, the table name included, is a ClickHouse server-side {name:Type} bind."""
    if not isinstance(filters, Filters):
        raise TypeError("filters must be a validated Filters")
    params = {"db": settings.ICPANEL_CH_DATABASE, "table": settings.ICPANEL_CH_TABLE, "router": _ip(router),
              "start": start.astimezone(UTC).strftime(CH_TIME), "end": end.astimezone(UTC).strftime(CH_TIME),
              "limit": int(limit) + 1}
    where = ["router_ip = {router:IPv4}", "timestamp >= {start:DateTime('UTC')}", "timestamp <= {end:DateTime('UTC')}"]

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


def parse_alog_row(row, router):
    ts, proto, src, sport, pub, pport, dst, dport, end = row
    return Flow(router, str(proto).upper(), str(src), sport or None, str(pub), pport or None, str(dst),
                dport or None, _utc(ts), _utc(end))


def alog_flows(router, filters, start, end, limit, keep, newest_first=True, deadline=None):
    """NAT log rows of one router from ClickHouse, filters pushed down, at most limit + 1 rows read."""
    if not settings.ICPANEL_CH_HOST:
        raise ComplianceError("Log server not configured (ICPANEL_CH_HOST is empty).")
    remaining = (time.monotonic() + NFDUMP_TIMEOUT if deadline is None else deadline) - time.monotonic()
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
    flows = [parse_alog_row(row, router) for row in result.result_rows]
    return [f for f in flows if start <= f.start <= end and keep(f)]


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

    router: a Nas IP to restrict to (default all routers, inactive too: their old flows still count).
    identity: {username|customer_id|cnic: value}; resolved to (router, framed IP, time) ranges from radacct first.
    """
    if not isinstance(filters, Filters):
        raise TypeError("filters must be a validated Filters")
    if not timedelta(0) < end - start <= MAX_WINDOW:
        raise ComplianceError("The time window must be more than 0 and at most 24 hours.")
    routers = {n.ip: n for n in Nas.objects.all()}
    if router is not None:
        routers = {ip: n for ip, n in routers.items() if ip == router}
    if identity:
        targets = []
        for r, ip, t0, t1 in resolve_ranges(identity, start, end):
            narrowed = replace(filters, private_ip=ip)
            if r in routers and filters.private_ip in ("", narrowed.private_ip) and t0 < t1:
                targets.append((r, narrowed, t0, t1))
    else:
        targets = [(ip, filters, start, end) for ip in routers]
    attributor = Attributor(start, end)
    flows = []
    deadline = time.monotonic() + NFDUMP_TIMEOUT  # one budget for the whole search, not one per router
    for r, flt, t0, t1 in targets:
        def keep(f, flt=flt):
            return flt.matches(f) and not (flt.unattributed and attributor.session(f))

        source = routers[r].annex_a_source
        if source == Nas.SOURCE_ALOG:
            flows += alog_flows(r, flt, t0, t1, limit, keep, newest_first, deadline=deadline)
        elif source == Nas.SOURCE_SYSLOG:
            flows += syslog_flows(r, flt, t0, t1, limit, keep, newest_first)
        else:
            flows += nfdump_flows(r, flt, t0, t1, limit, keep, newest_first, deadline=deadline)
    flows.sort(key=lambda f: f.start, reverse=newest_first)
    return [attributor.row(f) for f in flows[:limit]], len(flows) > limit
