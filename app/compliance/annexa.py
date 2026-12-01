"""Annex-A connection logs, built at query time.

Flows come from nfdump (routers with annex_a_source=ipfix) or from the srcnat syslog lines (annex_a_source=syslog).
Each flow is then joined to radacct (same router, framed IP, half-open session window) and to the customer
snapshot valid at the flow start. Nothing is pre-joined.
"""

import gzip
import ipaddress
import os
import re
import subprocess
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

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
TIME_FORMAT = "%d-%m-%Y %H:%M:%S"
MAX_WINDOW = timedelta(hours=24)
MERGE_GAP = timedelta(minutes=30, seconds=60)  # router active timeout (30 min) + 60 s
NFDUMP_TIMEOUT = 300

# Phase 0 confirms these against the installed nfdump: the output tokens (start, end, proto, src ip, src port,
# NAT src ip, NAT src port, dst ip, dst port; comma separated) and the filter keywords for the post-NAT source.
NFDUMP_FORMAT = "fmt:%ts,%te,%pr,%sa,%sp,%xsa,%xsp,%da,%dp"
NFDUMP_NAT_IP = "src xip"
NFDUMP_NAT_PORT = "src xport"

# MikroTik srcnat log line (rule with log=yes log-prefix=icnat), RouterOS v6 and v7. Phase 0 records real lines.
# <recv RFC3339> ... icnat srcnat: in:<pppoe-user> out:ether1, ..., proto TCP (SYN), a:p->d:p, NAT (a:p->pub:p)->d:p
_IP4 = r"\d{1,3}(?:\.\d{1,3}){3}"
SRCNAT_RE = re.compile(
    rf"^(?P<recv>\S+)\s.*?icnat.*?\bin:(?P<iface>[^\s,]+).*?"
    rf"proto (?P<proto>\w+)(?: \([^)]*\))?,\s*"
    rf"(?P<src>{_IP4})(?::(?P<sport>\d+))?->(?P<dst>{_IP4})(?::(?P<dport>\d+))?,\s*"
    rf"NAT \({_IP4}(?::\d+)?->(?P<pub>{_IP4})(?::(?P<pport>\d+))?\)"
)


class ComplianceError(Exception):
    """A search that cannot run (nfdump missing, timeout, PDF unavailable); shown to the user."""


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


@dataclass(frozen=True)
class Criteria:
    """One validated search field. Only these values ever reach an nfdump filter."""

    field: str  # public | private | dest
    ip: str
    port: int | None = None

    def __post_init__(self):
        if self.field not in ("public", "private", "dest"):
            raise ValueError("bad field")
        object.__setattr__(self, "ip", str(ipaddress.ip_address(self.ip)))  # ValueError on anything else
        if self.port is not None:
            if self.field != "public" or type(self.port) is not int or not 0 <= self.port <= 65535:
                raise ValueError("bad port")

    def nfdump_filter(self):
        if self.field == "private":
            return f"src ip {self.ip}"
        if self.field == "dest":
            return f"dst ip {self.ip}"
        if self.port is None:  # NAT source or plain source (static public IP)
            return f"(src ip {self.ip} or {NFDUMP_NAT_IP} {self.ip})"
        return (
            f"((src ip {self.ip} and src port {self.port}) or "
            f"({NFDUMP_NAT_IP} {self.ip} and {NFDUMP_NAT_PORT} {self.port}))"
        )

    def matches(self, f):
        if self.field == "private":
            return f.src == self.ip
        if self.field == "dest":
            return f.dst == self.ip
        return any(ip == self.ip and (self.port is None or port == self.port) for ip, port in
                   ((f.pub, f.pport), (f.src, f.sport)))


def _port(value):
    return int(value) if value and value.isdigit() else None


def _blank(port):
    return "" if port is None else port


def fmt_time(dt):
    return timezone.localtime(dt, PKT).strftime(TIME_FORMAT) if dt else NOT_AVAILABLE


# ---------------------------------------------------------------- flow source (nfdump)


def nfdump_argv(directory, start, end, criteria, limit):
    if not isinstance(criteria, Criteria):
        raise TypeError("criteria must be a validated Criteria")
    window = "-".join(timezone.localtime(t, PKT).strftime("%Y/%m/%d.%H:%M:%S") for t in (start, end))
    return ["nfdump", "-R", str(directory), "-t", window, "-q", "-c", str(int(limit)), "-o", NFDUMP_FORMAT,
            criteria.nfdump_filter()]


def run_nfdump(argv):
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=NFDUMP_TIMEOUT, check=False,
                              env={**os.environ, "TZ": "Asia/Karachi"})
    except FileNotFoundError as exc:
        raise ComplianceError("nfdump is not installed on this server.") from exc
    except subprocess.TimeoutExpired as exc:
        raise ComplianceError("nfdump timed out; narrow the time window.") from exc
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


def nfdump_flows(router, criteria, start, end, limit):
    base = settings.ICPANEL_FLOW_DIR / router
    # nfcapd -S 1 day directories; both PKT and UTC dates, as nfcapd names files in the server's local time.
    days = sorted({t.astimezone(tz).date() for t in (start, end) for tz in (PKT, ZoneInfo("UTC"))})
    flows = []
    for day in days:
        directory = base / f"{day:%Y/%m/%d}"
        if directory.is_dir():
            flows += parse_nfdump(run_nfdump(nfdump_argv(directory, start, end, criteria, limit)), router)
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


def syslog_flows(router, criteria, start, end, limit):
    flows = []
    day, last = timezone.localtime(start, PKT).date(), timezone.localtime(end, PKT).date()
    while day <= last and len(flows) < limit:
        fh = open_log(settings.ICPANEL_SYSLOG_DIR / router / f"{day}.log")
        if fh:
            with fh:
                for line in fh:
                    if "icnat" not in line:
                        continue
                    f = parse_srcnat(line, router)
                    if f and start <= f.start <= end and criteria.matches(f):
                        flows.append(f)
                        if len(flows) >= limit:
                            break
        day += timedelta(days=1)
    return flows


# ---------------------------------------------------------------- attribution and search


def attribute(flows):
    """Annex-A rows: radacct on the same router + framed IP with start <= flow < coalesce(stop, now)."""
    if not flows:
        return []
    now = timezone.now()
    lo, hi = min(f.start for f in flows), max(f.start for f in flows)
    port_map = {(p.protocol, p.port): p.label for p in PortAppMap.objects.all()}
    sessions, customers, versions = {}, {}, {}
    rows = []
    for f in flows:
        key = (f.router, f.src)
        if key not in sessions:
            sessions[key] = list(
                RadAcct.objects.filter(nasipaddress=f.router, framedipaddress=f.src, acctstarttime__lte=hi)
                .filter(Q(acctstoptime__isnull=True) | Q(acctstoptime__gt=lo))
                .order_by("-acctstarttime")
                .only("username", "acctstarttime", "acctstoptime")
            )
        session = next((s for s in sessions[key] if s.acctstarttime <= f.start < (s.acctstoptime or now)), None)
        snap = None
        if session:
            user = session.username
            if user not in customers:
                customers[user] = (Service.objects.filter(pppoe_username=user)
                                   .values_list("customer_id", flat=True).first())
            cid = customers[user]
            if cid is not None:
                if cid not in versions:  # same half-open rule as CustomerVersion.at, one query per customer
                    versions[cid] = list(CustomerVersion.objects.filter(customer_id=cid).order_by("-valid_from"))
                snap = next((v.snapshot for v in versions[cid]
                             if v.valid_from <= f.start and (v.valid_to is None or f.start < v.valid_to)), None)
        label = port_map.get((f.proto.lower(), f.dport))
        app = f"{f.proto} / {label or f.dport}" if f.dport is not None else f.proto
        if session:
            subscriber = f"{snap['customer_id']} / {session.username}" if snap else session.username
        else:
            subscriber = NOT_FOUND
        rows.append([
            f.src, _blank(f.sport), f.pub, _blank(f.pport), f.dst, _blank(f.dport), app, fmt_time(f.start),
            fmt_time(f.end), subscriber,
            *((snap.get("cnic"), snap.get("address"), snap.get("mobile")) if snap else (NOT_FOUND,) * 3),
        ])
    return rows


def cnic_variants(value):
    digits = re.sub(r"\D", "", value)
    return {value, digits, f"{digits[:5]}-{digits[5:12]}-{digits[12:]}"}


def resolve_ranges(kind, value, start, end):
    """Username, Customer ID or CNIC -> [(router ip, framed ip, from, to)] from radacct, clipped to the window."""
    if kind == "username":
        users = [value]
    elif kind == "customer_id":
        users = list(Service.objects.filter(customer__customer_id=value).values_list("pppoe_username", flat=True))
    else:
        users = list(Service.objects.filter(customer__cnic__in=cnic_variants(value))
                     .values_list("pppoe_username", flat=True))
    sessions = (RadAcct.objects.filter(username__in=users, framedipaddress__isnull=False, acctstarttime__lt=end)
                .filter(Q(acctstoptime__isnull=True) | Q(acctstoptime__gt=start)))
    return [(s.nasipaddress, s.framedipaddress, max(s.acctstarttime, start), min(s.acctstoptime or end, end))
            for s in sessions]


DIRECT_FIELDS = {"public_ip": "public", "private_ip": "private", "dest_ip": "dest"}


def search(kind, value, start, end, port=None, limit=1000):
    """Return (rows in ANNEX_A_COLUMNS order, truncated)."""
    if not timedelta(0) < end - start <= MAX_WINDOW:
        raise ComplianceError("The time window must be more than 0 and at most 24 hours.")
    routers = {n.ip: n for n in Nas.objects.all()}  # inactive routers too: their old flows still count
    if kind in DIRECT_FIELDS:
        crit = Criteria(DIRECT_FIELDS[kind], value, port)
        targets = [(ip, crit, start, end) for ip in routers]
    else:
        targets = [(r, Criteria("private", ip), t0, t1) for r, ip, t0, t1 in resolve_ranges(kind, value, start, end)]
    flows = []
    for router, crit, t0, t1 in targets:
        nas = routers.get(router)
        if nas is None:
            continue
        source = syslog_flows if nas.annex_a_source == Nas.SOURCE_SYSLOG else nfdump_flows
        flows += source(router, crit, t0, t1, limit + 1)
    flows.sort(key=lambda f: f.start)
    return attribute(flows[:limit]), len(flows) > limit
