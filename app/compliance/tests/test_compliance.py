import gzip
import ipaddress
import json
import os
import tarfile
from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

import pytest
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from compliance import annexa
from compliance.annexa import ANNEX_A_COLUMNS, NOT_AVAILABLE, NOT_FOUND, PKT, Filters, Flow
from compliance.integrity import manifest_path, verify
from compliance.models import ArchiveJob, PortAppMap
from compliance.seed import seed_port_map
from core.models import AuditLog
from customers.models import ANNEX_B_COLUMNS, Area, City, Customer, CustomerVersion, Package, Service
from radius.models import Nas, RadAcct

T0 = datetime(2026, 11, 30, 10, 0, tzinfo=PKT)

V7_TCP = ("2026-11-30T10:00:05+05:00 192.168.88.1 firewall,info icnat srcnat: in:<pppoe-xyz.fsd.0001> out:ether1, "
          "connection-state:new src-mac aa:bb:cc:dd:ee:ff, proto TCP (SYN), 100.64.0.10:51234->142.250.1.1:443, "
          "NAT (100.64.0.10:51234->203.0.113.5:40001)->142.250.1.1:443, len 60")
V6_UDP = ("2026-11-30T10:00:07+05:00 192.168.88.1 firewall,info icnat srcnat: in:<pppoe-xyz.fsd.0001> out:ether1, "
          "src-mac aa:bb:cc:dd:ee:ff, proto UDP, 100.64.0.10:5353->8.8.8.8:53, "
          "NAT (100.64.0.10:5353->203.0.113.5:40002)->8.8.8.8:53, len 72")


@pytest.fixture
def dirs(settings, tmp_path):
    for name in ("FLOW", "SYSLOG", "ARCHIVE", "INTEGRITY"):
        path = tmp_path / name.lower()
        path.mkdir()
        setattr(settings, f"ICPANEL_{name}_DIR", path)
    return tmp_path


def make_nas(ip="192.168.88.1", source="ipfix", name=None):
    return Nas.objects.create(name=name or f"R-{ip}", ip=ip, routeros_version=7, annex_a_source=source,
                              radius_secret="s")


def make_customer(n, nas, cnic="35202-1234567-1"):
    city, _ = City.objects.get_or_create(code="FSD", defaults={"name": "Faisalabad"})
    area, _ = Area.objects.get_or_create(city=city, name="Madina Town")
    package, _ = Package.objects.get_or_create(name="10M", defaults={"download_mbps": 10, "upload_mbps": 10,
                                                                      "price": Decimal("2000")})
    c = Customer.objects.create(customer_id=f"FSD-{n:04d}", name=f"Cust {n}", mobile=f"0300000000{n}", cnic=cnic,
                                address=f"House {n}", area=area, city=city, latitude=Decimal("31.4"),
                                longitude=Decimal("73.1"), created_at=T0 - timedelta(days=30))
    CustomerVersion.record(c, at=T0 - timedelta(days=30))
    Service.objects.create(customer=c, pppoe_username=f"xyz.fsd.{n:04d}", pppoe_password="p", package=package,
                           nas=nas)
    return c


def make_session(user, nas_ip, ip, start, stop=None):
    return RadAcct.objects.create(acctsessionid=f"{user}{start:%H%M}", acctuniqueid=f"{user}-{nas_ip}-{start:%H%M}",
                                  username=user, nasipaddress=nas_ip, framedipaddress=ip, acctstarttime=start,
                                  acctstoptime=stop)


def flow(router="192.168.88.1", src="100.64.0.10", start=T0, **kw):
    base = dict(router=router, proto="TCP", src=src, sport=51234, pub="203.0.113.5", pport=40001,
                dst="142.250.1.1", dport=443, start=start, end=start + timedelta(minutes=1))
    return Flow(**{**base, **kw})


def test_annex_a_column_order():
    assert ANNEX_A_COLUMNS == [
        "Private IP", "Private Port", "Public IP", "Public Port", "Dest IP", "Dest Port", "Protocol / App",
        "Session Start Time", "Session End Time", "Subscriber / User ID", "CNIC/ID", "Address", "Phone No.",
    ]


def test_syslog_parser_tcp_and_udp():
    tcp = annexa.parse_srcnat(V7_TCP, "192.168.88.1")
    assert (tcp.proto, tcp.src, tcp.sport, tcp.pub, tcp.pport, tcp.dst, tcp.dport) == (
        "TCP", "100.64.0.10", 51234, "203.0.113.5", 40001, "142.250.1.1", 443)
    assert tcp.start == datetime(2026, 11, 30, 10, 0, 5, tzinfo=PKT) and tcp.end is None
    udp = annexa.parse_srcnat(V6_UDP, "192.168.88.1")
    assert (udp.proto, udp.pub, udp.pport, udp.dport) == ("UDP", "203.0.113.5", 40002, 53)
    assert annexa.parse_srcnat("2026-11-30T10:00:00+05:00 r system,info user admin logged in", "x") is None


@pytest.mark.django_db
def test_syslog_search_shows_not_available_end(dirs):
    nas = make_nas(source="syslog")
    make_customer(1, nas)
    make_session("xyz.fsd.0001", nas.ip, "100.64.0.10", T0 - timedelta(hours=1))
    log = dirs / "syslog" / nas.ip
    log.mkdir()
    with gzip.open(log / "2026-11-30.log.gz", "wt") as fh:
        fh.write(V7_TCP + "\n" + V6_UDP + "\nunrelated line\n")
    rows, truncated = annexa.search(Filters(public_ip="203.0.113.5", public_port=40001), T0, T0 + timedelta(hours=1))
    assert not truncated and len(rows) == 1
    assert rows[0][8] == NOT_AVAILABLE and rows[0][9] == "FSD-0001 / xyz.fsd.0001"


@pytest.mark.django_db
def test_attribution_half_open_and_ip_reuse():
    nas = make_nas()
    make_customer(1, nas, cnic="35202-1111111-1")
    make_customer(2, nas, cnic="35202-2222222-2")
    make_session("xyz.fsd.0001", nas.ip, "100.64.0.10", T0, T0 + timedelta(hours=1))
    make_session("xyz.fsd.0002", nas.ip, "100.64.0.10", T0 + timedelta(hours=1))  # same IP reused, still open
    rows = annexa.attribute([
        flow(start=T0),                              # start boundary: included
        flow(start=T0 + timedelta(minutes=59)),
        flow(start=T0 + timedelta(hours=1)),         # stop boundary: belongs to the next user
        flow(start=T0 - timedelta(seconds=1)),       # before any session
    ])
    assert [r[9] for r in rows] == ["FSD-0001 / xyz.fsd.0001", "FSD-0001 / xyz.fsd.0001",
                                    "FSD-0002 / xyz.fsd.0002", NOT_FOUND]
    assert rows[0][10:] == ["35202-1111111-1", "House 1", "03000000001"]
    assert rows[2][10] == "35202-2222222-2"
    assert rows[3][10:] == [NOT_FOUND] * 3
    assert rows[0][7] == "30-11-2026 10:00:00"


@pytest.mark.django_db
def test_two_routers_same_private_ip():
    r1, r2 = make_nas("192.168.88.1"), make_nas("192.168.89.1")
    make_customer(1, r1)
    make_customer(2, r2)
    make_session("xyz.fsd.0001", r1.ip, "100.64.0.10", T0 - timedelta(hours=1))
    make_session("xyz.fsd.0002", r2.ip, "100.64.0.10", T0 - timedelta(hours=1))
    rows = annexa.attribute([flow(router=r1.ip), flow(router=r2.ip)])
    assert [r[9] for r in rows] == ["FSD-0001 / xyz.fsd.0001", "FSD-0002 / xyz.fsd.0002"]


@pytest.mark.django_db
def test_customer_snapshot_at_flow_time():
    nas = make_nas()
    c = make_customer(1, nas)
    make_session("xyz.fsd.0001", nas.ip, "100.64.0.10", T0 - timedelta(hours=1))
    c.address = "New address"
    c.save()
    CustomerVersion.record(c, at=T0 + timedelta(minutes=30))
    rows = annexa.attribute([flow(start=T0), flow(start=T0 + timedelta(minutes=30))])
    assert [r[11] for r in rows] == ["House 1", "New address"]


def test_static_public_ip_without_nat_fields():
    text = ("2026-11-30 10:00:00.123, 2026-11-30 10:01:00.000, TCP, 203.0.113.50, 50000, 0.0.0.0, 0, "
            "1.1.1.1, 8443\n"
            "2026-11-30 10:00:00.000, 2026-11-30 10:00:01.000, UDP, 100.64.0.10, 5353, 203.0.113.5, 40002, "
            "8.8.8.8, 53\nSummary: total flows: 2\n")
    static, nat = annexa.parse_nfdump(text, "192.168.88.1")
    assert (static.pub, static.pport) == ("203.0.113.50", 50000)
    assert (nat.pub, nat.pport) == ("203.0.113.5", 40002)
    assert static.start == datetime(2026, 11, 30, 10, 0, 0, 123000, tzinfo=PKT)


@pytest.mark.django_db
def test_not_found_and_protocol_app():
    seed_port_map()
    rows = annexa.attribute([flow(dport=443), flow(dport=8443), flow(proto="UDP", dport=443)])
    assert [r[6] for r in rows] == ["TCP / HTTPS", "TCP / 8443", "UDP / QUIC"]
    assert all(r[9:] == [NOT_FOUND] * 4 for r in rows)


@pytest.mark.parametrize("kwargs", [
    {"public_ip": "203.0.113.5 or any"},
    {"public_ip": "203.0.113.5; rm -rf /"},
    {"dest_ip": 5},
    {"public_port": "80"},
    {"public_port": 70000},
    {"public_port": True},
    {"private_port": 0},
    {"proto": "ICMP"},
    {"apps": {("icmp", 1)}},
    {"unattributed": "yes"},
])
def test_filters_reject_bad_input(kwargs):
    with pytest.raises(ValueError):
        Filters(**kwargs)


def test_nfdump_filters_and_argv_type_check():
    assert Filters().nfdump_filter() == "any"
    assert Filters(private_ip="100.64.0.10").nfdump_filter() == "src ip 100.64.0.10"
    assert Filters(dest_ip="1.1.1.1").nfdump_filter() == "dst ip 1.1.1.1"
    assert Filters(public_ip="203.0.113.5", public_port=40001).nfdump_filter() == (
        "((src ip 203.0.113.5 and src port 40001) or (src xip 203.0.113.5 and src xport 40001))")
    assert Filters(public_port=40001).nfdump_filter() == "((src port 40001) or (src xport 40001))"
    assert Filters(proto="TCP", private_ip="100.64.0.10", private_port=5000, dest_port=443,
                   apps={("udp", 443), ("tcp", 443)}).nfdump_filter() == (
        "proto tcp and src ip 100.64.0.10 and src port 5000 and dst port 443 and "
        "((proto tcp and dst port 443) or (proto udp and dst port 443))")
    with pytest.raises(TypeError):
        annexa.nfdump_argv("/x", T0, T0, "src ip 1.1.1.1 or any", 10)


def flow_file(dirs, router, day, name, closed):
    """An nfcapd file whose mtime (close time) is `closed`."""
    path = dirs / "flow" / router / f"{day:%Y/%m/%d}" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    os.utime(path, (closed.timestamp(), closed.timestamp()))
    return path


@pytest.mark.django_db
def test_search_runs_nfdump_per_file_with_argv_list(dirs, monkeypatch):
    nas = make_nas()
    inside = flow_file(dirs, nas.ip, T0.date(), "nfcapd.202611301030", T0 + timedelta(minutes=35))
    flow_file(dirs, nas.ip, T0.date(), "nfcapd.202611300000", T0 - timedelta(hours=10))  # closed before the window
    calls = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stderr="", stdout=(
            "2026-11-30 10:00:00.000, 2026-11-30 10:30:00.000, TCP, 100.64.0.10, 51234, 203.0.113.5, 40001, "
            "142.250.1.1, 443\n"))

    monkeypatch.setattr(annexa.subprocess, "run", fake_run)
    rows, _ = annexa.search(Filters(private_ip="100.64.0.10"), T0, T0 + timedelta(hours=2))
    assert len(calls) == 1 and len(rows) == 1
    argv, kwargs = calls[0]
    assert argv[:3] == ["nfdump", "-r", str(inside)]
    assert argv[argv.index("-t") + 1] == "2026/11/30.10:00:00-2026/11/30.12:00:00"
    assert argv[-1] == "src ip 100.64.0.10" and argv[argv.index("-o") + 1] == annexa.NFDUMP_FORMAT
    assert 0 < kwargs["timeout"] <= annexa.NFDUMP_TIMEOUT and kwargs["env"]["TZ"] == "Asia/Karachi"
    with pytest.raises(ValueError):
        Filters(private_ip="100.64.0.10 or any")
    with pytest.raises(annexa.ComplianceError):
        annexa.search(Filters(), T0, T0 + timedelta(hours=25))
    assert len(calls) == 1


def test_split_flow_merge():
    a = flow(start=T0, end=T0 + timedelta(minutes=30))
    b = flow(start=T0 + timedelta(minutes=30, seconds=5), end=T0 + timedelta(minutes=45))
    far = flow(start=T0 + timedelta(hours=2), end=T0 + timedelta(hours=2, minutes=1))
    other = flow(start=T0 + timedelta(minutes=31), sport=1111)
    merged = annexa.merge_split([b, far, a, other])
    assert len(merged) == 3
    first = next(f for f in merged if f.start == T0)
    assert first.end == T0 + timedelta(minutes=45)
    assert a.end == T0 + timedelta(minutes=30)  # input not mutated


@pytest.mark.django_db
def test_integrity_chain_and_tamper_detection(dirs):
    nas_ip = "192.168.88.1"
    day = timezone.localdate() - timedelta(days=1)
    flow_file = dirs / "flow" / nas_ip / f"{day:%Y/%m/%d}" / f"nfcapd.{day:%Y%m%d}0000"
    flow_file.parent.mkdir(parents=True)
    flow_file.write_bytes(b"flowdata")
    log = dirs / "syslog" / nas_ip / f"{day}.log"
    log.parent.mkdir(parents=True)
    log.write_text(V7_TCP + "\n")
    start = datetime.combine(day, datetime.min.time(), tzinfo=PKT)
    make_session("u1", nas_ip, "100.64.0.10", start - timedelta(hours=2), start + timedelta(hours=1))

    call_command("integrity_run")
    assert not log.exists() and log.with_name(log.name + ".gz").exists()
    lines = manifest_path().read_text().splitlines()
    assert len(lines) == 3
    assert "u1" in (dirs / "integrity" / f"radacct-{day}.csv").read_text()
    assert json.loads(lines[0])["prev_hash"] == "0" * 64
    assert verify(manifest_path()) == []
    call_command("verify_integrity")

    call_command("integrity_run")  # idempotent
    assert len(manifest_path().read_text().splitlines()) == 3

    flow_file.write_bytes(b"tampered")
    assert any("hash mismatch" in p for p in verify(manifest_path()))
    flow_file.write_bytes(b"flowdata")

    edited = lines[:]
    entry = json.loads(edited[1])
    entry["size"] = 1
    edited[1] = json.dumps(entry, sort_keys=True)
    manifest_path().write_text("\n".join(edited) + "\n")
    assert any("line 3: hash chain broken" in p for p in verify(manifest_path()))


@pytest.mark.django_db
def test_integrity_exports_back_dated_close_exactly_once(dirs):
    d1 = timezone.localdate() - timedelta(days=2)
    d2 = d1 + timedelta(days=1)
    s1 = datetime.combine(d1, datetime.min.time(), tzinfo=PKT)
    on_time = make_session("ontime", "192.168.88.1", "100.64.0.10", s1, s1 + timedelta(hours=3))
    late = make_session("late", "192.168.88.1", "100.64.0.11", s1 - timedelta(hours=5))
    call_command("integrity_run", date=d1)
    # closed after the d1 run (NAS reboot / late Accounting-Stop) with a stop time back-dated into d1
    late.acctstoptime = s1 + timedelta(hours=4)
    late.save()
    make_session("today", "192.168.88.1", "100.64.0.12", s1 + timedelta(days=1, hours=1),
                 s1 + timedelta(days=1, hours=2))
    call_command("integrity_run", date=d2)

    def users(day):
        text = (dirs / "integrity" / f"radacct-{day}.csv").read_text()
        return sorted(line.split(",")[3] for line in text.splitlines()[1:])

    assert users(d1) == ["ontime"] and users(d2) == ["late", "today"]
    assert on_time.pk not in [int(line.split(",")[0]) for line in
                              (dirs / "integrity" / f"radacct-{d2}.csv").read_text().splitlines()[1:]]
    assert verify(manifest_path()) == []


@pytest.mark.django_db
def test_integrity_seeds_markers_from_existing_csvs(dirs):
    day = timezone.localdate() - timedelta(days=1)
    start = datetime.combine(day, datetime.min.time(), tzinfo=PKT)
    old = make_session("old", "192.168.88.1", "100.64.0.10", start - timedelta(days=2), start - timedelta(days=1))
    (dirs / "integrity" / f"radacct-{day - timedelta(days=1)}.csv").write_text(f"radacctid,x\n{old.pk},y\n")
    call_command("integrity_run")
    assert "old" not in (dirs / "integrity" / f"radacct-{day}.csv").read_text()  # exported by the old code


@pytest.mark.django_db
def test_verify_uses_effective_retention(dirs, settings):
    settings.ICPANEL_RETENTION_DAYS = 30  # retention_run still keeps 400 days, so a missing file is a problem
    from compliance.integrity import append_entries

    day = timezone.localdate() - timedelta(days=100)
    append_entries(manifest_path(), [{"date": str(day), "file": str(dirs / "gone.csv"), "sha256": "0", "size": 0}])
    assert any("missing" in p for p in verify(manifest_path()))


@pytest.mark.django_db
def test_retention_never_deletes_younger_than_400_days(dirs):
    today = timezone.localdate()
    nas_ip = "192.168.88.1"
    ages = {401: None, 400: None, 399: None, 1: None}
    for age in ages:
        d = today - timedelta(days=age)
        f = dirs / "flow" / nas_ip / f"{d:%Y/%m/%d}" / "nfcapd.x"
        f.parent.mkdir(parents=True)
        f.write_bytes(b"x")
        s = dirs / "syslog" / nas_ip / f"{d}.log.gz"
        s.parent.mkdir(parents=True, exist_ok=True)
        s.write_bytes(b"x")
        (dirs / "integrity" / f"radacct-{d}.csv").write_text("x")
        stop = timezone.now() - timedelta(days=age)
        make_session(f"u{age}", nas_ip, "100.64.0.10", stop - timedelta(hours=1), stop)
        ages[age] = (f, s, dirs / "integrity" / f"radacct-{d}.csv")
    open_session = make_session("open", nas_ip, "100.64.0.11", timezone.now() - timedelta(days=500))

    call_command("retention_run")
    for age, files in ages.items():
        assert all(p.exists() == (age <= 400) for p in files), age
    assert set(RadAcct.objects.values_list("username", flat=True)) == {"u400", "u399", "u1", "open"}
    assert RadAcct.objects.filter(pk=open_session.pk).exists()


@pytest.fixture
def admin_client(client, django_user_model):
    user = django_user_model.objects.create_superuser("admin", "a@example.com", "Admin-Pass-123")
    client.force_login(user)
    return client


@pytest.mark.django_db
def test_annex_b_export_headers(admin_client):
    make_customer(1, make_nas())
    response = admin_client.post(reverse("compliance:annex_b"), {"export": "csv"})
    assert response.status_code == 200
    lines = response.content.decode("utf-8-sig").splitlines()
    assert lines[0] == ",".join(label for _, label in ANNEX_B_COLUMNS)
    assert lines[1].startswith("FSD-0001,Cust 1,03000000001")
    assert AuditLog.objects.filter(action="compliance.annex_b_export").exists()


@pytest.mark.django_db
def test_annex_b_xlsx_and_pdf(admin_client):
    make_customer(1, make_nas())
    xlsx = admin_client.post(reverse("compliance:annex_b"), {"export": "xlsx"})
    assert xlsx.content[:2] == b"PK"
    try:
        import weasyprint  # noqa: F401
    except (ImportError, OSError):
        pytest.skip("weasyprint not importable here")
    pdf = admin_client.post(reverse("compliance:annex_b"), {"export": "pdf"})
    assert pdf.content[:4] == b"%PDF"


@pytest.mark.django_db
def test_search_export_is_audited(admin_client, dirs):
    nas = make_nas(source="syslog")
    log = dirs / "syslog" / nas.ip
    log.mkdir()
    (log / "2026-11-30.log").write_text(V7_TCP + "\n")
    window = {"window": "custom", "start": "2026-11-30T09:00", "end": "2026-11-30T11:00"}
    response = admin_client.post(reverse("compliance:connection_logs"), {
        **window, "cnic": "35202-1234567-1", "export": "csv"})
    assert response.status_code == 200
    response = admin_client.post(reverse("compliance:connection_logs"), {
        **window, "public_ip": "203.0.113.5", "export": "csv"})
    body = response.content.decode("utf-8-sig").splitlines()
    assert body[0] == ",".join(ANNEX_A_COLUMNS) and len(body) == 2
    rows = list(AuditLog.objects.filter(action="compliance.annex_a_export").order_by("at", "pk"))
    assert [r.after["rows"] for r in rows] == [0, 1]
    assert rows[0].after["cnic"] == "35202-1234567-1"
    assert rows[1].after["public_ip"] == "203.0.113.5" and rows[1].after["format"] == "csv"


@pytest.mark.django_db
def test_search_screen_and_bad_window(admin_client, dirs):
    response = admin_client.post(reverse("compliance:connection_logs"), {
        "window": "custom", "private_ip": "100.64.0.10", "start": "2026-11-30T09:00", "end": "2026-12-01T10:00"})
    assert response.status_code == 200 and response.context["form"].errors
    assert not AuditLog.objects.filter(action__startswith="compliance.").exists()
    response = admin_client.post(reverse("compliance:connection_logs"), {
        "window": "custom", "private_ip": "100.64.0.10", "start": "2026-11-30T09:00", "end": "2026-11-30T10:00"})
    assert response.status_code == 200
    assert AuditLog.objects.get(action="compliance.annex_a_search").after["rows"] == 0


@pytest.mark.django_db
def test_compliance_requires_role(client, django_user_model):
    user = django_user_model.objects.create_user("op", password="Operator-Pass-1")
    client.force_login(user)
    assert client.get(reverse("compliance:annex_b")).status_code == 403


@pytest.mark.django_db
def test_archive_job_builds_tar_zst(dirs, django_user_model):
    day = timezone.localdate() - timedelta(days=1)
    f = dirs / "flow" / "192.168.88.1" / f"{day:%Y/%m/%d}" / "nfcapd.1"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"x")
    make_customer(1, make_nas())
    job = ArchiveJob.objects.create(date_from=day, date_to=day)
    call_command("run_jobs")
    job.refresh_from_db()
    assert job.status == "done", job.error
    with tarfile.open(job.path, "r:zst") as tar:
        names = set(tar.getnames())
    assert {"radacct.csv", "customers-annex-b.csv", "customer-versions.json", "README.txt",
            f"flows/192.168.88.1/{day:%Y/%m/%d}/nfcapd.1"} <= names


@pytest.mark.django_db
def test_seed_port_map_idempotent():
    seed_port_map()
    PortAppMap.objects.filter(protocol="tcp", port=80).update(label="Web")
    seed_port_map()
    assert PortAppMap.objects.count() == 10
    assert PortAppMap.objects.get(protocol="tcp", port=80).label == "Web"


def test_safe_cell_blocks_formulas_but_keeps_numbers():
    from compliance.exports import safe_cell
    assert safe_cell("-1+cmd|' /C calc'!A0").startswith("'")
    assert safe_cell("+1+1").startswith("'") and safe_cell("=1+1").startswith("'")
    assert safe_cell("@SUM(A1)").startswith("'")
    assert safe_cell("+92 300-1234567") == "+92 300-1234567" and safe_cell("-5") == "-5"
    assert safe_cell("Madina Town") == "Madina Town" and safe_cell(None) == "" and safe_cell(7) == 7


def test_parse_real_forward_chain_line_v7():
    """Line captured from a production RouterOS v7 router (forward-chain log rule, prefix icnat), via rsyslog."""
    from compliance.annexa import parse_srcnat
    from radius.models import Nas

    line = ("2026-12-01T17:40:30.123456+05:00 <134>Dec  1 17:40:30 MikroTik icnat forward: in:<pppoe-6raheemgaz49a> "
            "out:vlan2433-shahzad, connection-state:new,snat proto UDP, 10.31.16.65:55963->34.18.132.255:15055, "
            "NAT (10.31.16.65:55963->103.73.100.109:55963)->34.18.132.255:15055, len 33")
    flow = parse_srcnat(line, Nas(name="n", ip="10.0.0.1"))
    assert (flow.proto, flow.src, flow.sport, flow.pub, flow.pport, flow.dst, flow.dport) == (
        "UDP", "10.31.16.65", 55963, "103.73.100.109", 55963, "34.18.132.255", 15055)
    assert flow.start.utcoffset().total_seconds() == 5 * 3600 and flow.end is None


# ---------------------------------------------------------------- latest view, filters, sort, exports


def nat_line(at, proto, src, sport, dst, dport, pub, pport):
    """A forward-chain icnat line as rsyslog writes it (receive time prefix)."""
    return (f"{at.isoformat()} 192.168.88.1 firewall,info icnat forward: in:<pppoe-x> out:ether1, "
            f"connection-state:new,snat proto {proto}, {src}:{sport}->{dst}:{dport}, "
            f"NAT ({src}:{sport}->{pub}:{pport})->{dst}:{dport}, len 60")


def write_log(dirs, nas_ip, day, lines):
    path = dirs / "syslog" / nas_ip / f"{day}.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(line + "\n" for line in lines))
    return path


@pytest.fixture
def three_flows(dirs):
    """Syslog router, user 1 owns 100.64.0.10; 100.64.0.20 has no session. Dest ports identify the flows."""
    nas = make_nas(source="syslog")
    make_customer(1, nas)
    make_session("xyz.fsd.0001", nas.ip, "100.64.0.10", T0 - timedelta(hours=1))
    seed_port_map()
    write_log(dirs, nas.ip, T0.date(), [
        nat_line(T0 + timedelta(seconds=5), "TCP", "100.64.0.10", 51234, "142.250.1.1", 443, "203.0.113.5", 40001),
        "2026-11-30T10:00:06+05:00 192.168.88.1 system,info user admin logged in",
        nat_line(T0 + timedelta(seconds=7), "UDP", "100.64.0.10", 5353, "8.8.8.8", 53, "203.0.113.5", 40002),
        nat_line(T0 + timedelta(seconds=9), "TCP", "100.64.0.20", 6000, "1.1.1.1", 80, "203.0.113.6", 40003),
    ])
    return nas


def dports(rows):
    return [r[5] for r in rows]


@pytest.mark.django_db
@pytest.mark.parametrize("filters, identity, expected", [
    ({}, None, [80, 53, 443]),
    ({"proto": "UDP"}, None, [53]),
    ({"private_ip": "100.64.0.20"}, None, [80]),
    ({"private_port": 5353}, None, [53]),
    ({"public_ip": "203.0.113.6"}, None, [80]),
    ({"public_port": 40001}, None, [443]),
    ({"dest_ip": "8.8.8.8"}, None, [53]),
    ({"dest_port": 80}, None, [80]),
    ({"apps": {("tcp", 443)}}, None, [443]),
    ({"unattributed": True}, None, [80]),
    ({}, {"username": "xyz.fsd.0001"}, [53, 443]),
    ({}, {"customer_id": "FSD-0001"}, [53, 443]),
    ({}, {"cnic": "3520212345671"}, [53, 443]),
    ({"proto": "TCP"}, {"cnic": "35202-1234567-1"}, [443]),          # combined: identity AND protocol
    ({"proto": "TCP", "public_ip": "203.0.113.5", "dest_port": 443}, None, [443]),
    ({"proto": "UDP", "dest_port": 80}, None, []),
    ({"private_ip": "100.64.0.20"}, {"username": "xyz.fsd.0001"}, []),  # IP of another user
    ({}, {"username": "xyz.fsd.0001", "customer_id": "FSD-0002"}, []),  # identities AND, no common user
])
def test_each_filter_narrows(three_flows, filters, identity, expected):
    rows, truncated = annexa.search(Filters(**filters), T0, T0 + timedelta(hours=1), identity=identity)
    assert dports(rows) == expected and not truncated


@pytest.mark.django_db
def test_sort_order_and_truncation(three_flows):
    window = (T0, T0 + timedelta(hours=1))
    assert dports(annexa.search(Filters(), *window, newest_first=False)[0]) == [443, 53, 80]
    rows, truncated = annexa.search(Filters(), *window, limit=2)
    assert dports(rows) == [80, 53] and truncated
    rows, truncated = annexa.search(Filters(), *window, limit=2, newest_first=False)
    assert dports(rows) == [443, 53] and truncated


@pytest.mark.django_db
def test_router_filter(dirs, three_flows):
    other = make_nas("192.168.89.1", source="syslog")
    write_log(dirs, other.ip, T0.date(), [
        nat_line(T0 + timedelta(minutes=1), "TCP", "100.64.0.30", 7000, "9.9.9.9", 853, "203.0.113.7", 40004)])
    window = (T0, T0 + timedelta(hours=1))
    assert sorted(dports(annexa.search(Filters(), *window)[0])) == [53, 80, 443, 853]
    assert dports(annexa.search(Filters(), *window, router=other.ip)[0]) == [853]
    assert dports(annexa.search(Filters(), *window, router="10.9.9.9")[0]) == []


@pytest.mark.django_db
def test_reverse_lines_reads_backwards(tmp_path):
    path = tmp_path / "x.log"
    path.write_text("".join(f"line {i}\n" for i in range(5000)))
    lines = list(annexa.reverse_lines(path, block=97))
    assert lines[0] == "line 4999" and lines[-1] == "line 0" and len(lines) == 5000


@pytest.mark.django_db
def test_latest_view_by_default(admin_client, dirs, monkeypatch):
    """GET with no input: last hour, all routers (syslog + IPFIX), newest first, latest files only."""
    now = timezone.now()
    today = timezone.localdate()
    syslog_nas = make_nas("192.168.88.1", source="syslog")
    ipfix_nas = make_nas("192.168.89.1", source="ipfix")
    customer = make_customer(1, syslog_nas)
    make_session("xyz.fsd.0001", syslog_nas.ip, "100.64.0.10", now - timedelta(hours=3))
    write_log(dirs, syslog_nas.ip, today, [
        nat_line(now - timedelta(hours=2), "TCP", "100.64.0.10", 1, "1.1.1.1", 81, "203.0.113.5", 40001),  # too old
        nat_line(now - timedelta(minutes=50), "TCP", "100.64.0.10", 2, "1.1.1.1", 82, "203.0.113.5", 40002),
        nat_line(now - timedelta(minutes=5), "TCP", "100.64.0.99", 3, "1.1.1.1", 83, "203.0.113.5", 40003),
    ])
    recent = flow_file(dirs, ipfix_nas.ip, today, "nfcapd.recent", now - timedelta(minutes=1))
    flow_file(dirs, ipfix_nas.ip, today, "nfcapd.old", now - timedelta(hours=3))
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        t = timezone.localtime(now - timedelta(minutes=20), PKT).strftime("%Y-%m-%d %H:%M:%S.000")
        return SimpleNamespace(returncode=0, stderr="", stdout=(
            f"{t}, {t}, UDP, 100.64.0.50, 5000, 203.0.113.9, 41000, 8.8.8.8, 84\n"))

    monkeypatch.setattr(annexa.subprocess, "run", fake_run)
    response = admin_client.get(reverse("compliance:connection_logs"))
    assert response.status_code == 200
    assert [c[2] for c in calls] == [str(recent)] and calls[0][-1] == "any"
    rows = response.context["rows"]
    assert [dict(cells)["Dest Port"] for cells, _, _ in rows] == [83, 84, 82]  # newest first
    assert [not_found for *_, not_found in rows] == [True, True, False]
    assert rows[2][1] == customer.pk
    html = response.content.decode()
    # The subscriber opens Annex-B on that customer (POST, so nothing personal goes into the URL).
    assert f'name="customer" value="{customer.pk}"' in html and reverse("compliance:annex_b") in html
    assert "table-warning" in html
    assert 'data-label="Subscriber / User ID"' in html
    entry = AuditLog.objects.get(action="compliance.annex_a_latest")
    assert entry.after["rows"] == 3 and entry.after["window"] == "1h" and not entry.after["truncated"]
    assert not AuditLog.objects.filter(action="compliance.annex_a_search").exists()


@pytest.mark.django_db
@pytest.mark.parametrize("data", [
    {"private_ip": "100.64.0.300"},
    {"public_ip": "203.0.113.5 or any"},
    {"dest_port": "0"},
    {"public_port": "65536"},
    {"private_port": "80; ls"},
    {"cnic": "123"},
    {"customer_id": "FSD-0001 or 1=1"},
    {"window": "custom", "start": "2026-11-30T09:00"},
    {"window": "custom", "start": "2026-11-30T09:00", "end": "2026-12-01T09:01"},
    {"window": "forever"},
])
def test_bad_inputs_rejected(admin_client, monkeypatch, data):
    monkeypatch.setattr(annexa.subprocess, "run", lambda *a, **k: pytest.fail("nfdump must not run"))
    response = admin_client.post(reverse("compliance:connection_logs"), data)
    assert response.status_code == 200 and response.context["form"].errors
    assert not AuditLog.objects.filter(action__startswith="compliance.").exists()


@pytest.mark.django_db
def test_presets_set_the_window(admin_client, dirs):
    before = timezone.now()
    admin_client.post(reverse("compliance:connection_logs"), {"window": "15m"})
    admin_client.post(reverse("compliance:connection_logs"), {"window": "today", "sort": "asc"})
    first, second = AuditLog.objects.filter(action="compliance.annex_a_search").order_by("pk")
    start, end = (datetime.fromisoformat(first.after[k]) for k in ("start", "end"))
    assert end - start == timedelta(minutes=15) and end >= before
    start = datetime.fromisoformat(second.after["start"])
    assert timezone.localtime(start, PKT).time() == datetime.min.time() and second.after["sort"] == "asc"


@pytest.mark.django_db
def test_export_uses_same_filters_and_is_post_only(admin_client, three_flows):
    url = reverse("compliance:connection_logs")
    get = admin_client.get(url, {"export": "csv", "dest_port": "53"})
    assert get["Content-Type"].startswith("text/html") and "Content-Disposition" not in get
    data = {"window": "custom", "start": "2026-11-30T09:30", "end": "2026-11-30T10:30", "protocol": "TCP",
            "app": "HTTPS"}
    screen = admin_client.post(url, data)
    assert [dict(cells)["Dest Port"] for cells, _, _ in screen.context["rows"]] == [443]
    export = admin_client.post(url, {**data, "export": "csv"})
    body = export.content.decode("utf-8-sig").splitlines()
    assert export["Content-Disposition"] == 'attachment; filename="annex-a.csv"'
    assert len(body) == 2 and body[1].startswith("100.64.0.10,51234,203.0.113.5,40001,142.250.1.1,443,TCP / HTTPS")
    audit_row = AuditLog.objects.get(action="compliance.annex_a_export")
    assert audit_row.after["app"] == "HTTPS" and audit_row.after["protocol"] == "TCP"
    assert audit_row.after["rows"] == 1 and audit_row.after["format"] == "csv"
    search_row = AuditLog.objects.get(action="compliance.annex_a_search")
    assert search_row.after["rows"] == 1 and search_row.after["format"] == "screen"


@pytest.mark.django_db
def test_unattributed_only_via_form(admin_client, three_flows):
    response = admin_client.post(reverse("compliance:connection_logs"), {
        "window": "custom", "start": "2026-11-30T09:30", "end": "2026-11-30T10:30", "unattributed": "on"})
    rows = response.context["rows"]
    assert [dict(cells)["Private IP"] for cells, _, _ in rows] == ["100.64.0.20"] and rows[0][2]
    assert AuditLog.objects.get(action="compliance.annex_a_search").after["unattributed"] == "True"


@pytest.mark.django_db
def test_annex_b_excludes_drafts(admin_client, dirs):
    nas = make_nas()
    make_customer(1, nas)
    draft = make_customer(2, nas, cnic="35202-2222222-2")
    Customer.objects.filter(pk=draft.pk).update(status="draft")
    body = admin_client.post(reverse("compliance:annex_b"), {"export": "csv"}).content.decode("utf-8-sig")
    assert "FSD-0001" in body and "FSD-0002" not in body
    assert AuditLog.objects.get(action="compliance.annex_b_export").after["rows"] == 1
    assert admin_client.post(reverse("compliance:annex_b"), {"status": ""}).context["count"] == 1


# ---- Alog log server (ClickHouse) source ----

T0_UTC = datetime(2026, 11, 30, 5, 0)  # naive UTC, as ClickHouse DateTime('UTC') may come back


def ch_row(minute=0, proto="tcp", src="100.64.0.10", sport=51234, pub="203.0.113.5", pport=40001,
           dst="142.250.1.1", dport=443, end=None):
    return (T0_UTC + timedelta(minutes=minute), proto, ipaddress.IPv4Address(src), sport, ipaddress.IPv4Address(pub),
            pport, ipaddress.IPv4Address(dst), dport, end)


@pytest.fixture
def ch(settings, monkeypatch):
    settings.ICPANEL_CH_HOST = "127.0.0.1"
    client = SimpleNamespace(rows=[], calls=[], closed=False)

    def query(sql, parameters=None, settings=None):
        client.calls.append((sql, parameters, settings))
        return SimpleNamespace(result_rows=client.rows)

    def close():
        client.closed = True

    client.query, client.close = query, close
    get_client = mock.Mock(return_value=client)
    monkeypatch.setattr(annexa.clickhouse_connect, "get_client", get_client)
    client.get_client = get_client
    return client


def test_alog_query_is_parameterised_with_filters_pushed_down(settings):
    flt = Filters(proto="TCP", private_ip="100.64.0.10", private_port=51234, public_ip="203.0.113.5",
                  public_port=40001, dest_ip="142.250.1.1", dest_port=443, apps=frozenset({("tcp", 443)}))
    sql, params = annexa.alog_query("192.168.88.1", flt, T0, T0 + timedelta(hours=1), 500)
    for value in ("100.64.0.10", "203.0.113.5", "142.250.1.1", "192.168.88.1", "51234", "40001", "network_logs",
                  "nat_logs", "05:00:00"):
        assert value not in sql  # no user or config value is interpolated
    assert "FROM {db:Identifier}.{table:Identifier}" in sql
    for fragment in ("router_ip = {router:IPv4}", "timestamp >= {start:DateTime('UTC')}",
                     "timestamp <= {end:DateTime('UTC')}", "protocol = {proto:String}",
                     "private_ip = {private_ip:IPv4}", "private_port = {private_port:UInt16}",
                     "((public_ip = {public_ip:IPv4} AND public_port = {public_port:UInt16}) OR "
                     "(private_ip = {public_ip:IPv4} AND private_port = {public_port:UInt16}))",
                     "dest_ip = {dest_ip:IPv4}", "dest_port = {dest_port:UInt16}",
                     "((protocol = {app_proto0:String} AND dest_port = {app_port0:UInt16}))",
                     "ORDER BY timestamp DESC LIMIT {limit:UInt32}"):
        assert fragment in sql
    assert params == {"db": "network_logs", "table": "nat_logs", "router": "192.168.88.1",
                      "start": "2026-11-30 05:00:00", "end": "2026-11-30 06:00:00", "limit": 501, "proto": "TCP",
                      "private_ip": "100.64.0.10", "private_port": 51234, "public_ip": "203.0.113.5",
                      "public_port": 40001, "dest_ip": "142.250.1.1", "dest_port": 443, "app_proto0": "TCP",
                      "app_port0": 443}
    settings.ICPANEL_CH_TABLE = "x; DROP TABLE y"
    sql, params = annexa.alog_query("192.168.88.1", Filters(), T0, T0 + timedelta(hours=1), 10, newest_first=False)
    assert "DROP" not in sql and params["table"] == "x; DROP TABLE y"
    assert "ORDER BY timestamp ASC" in sql and "protocol" not in sql.split("WHERE")[1]
    with pytest.raises(TypeError):
        annexa.alog_query("192.168.88.1", {"proto": "TCP"}, T0, T0, 1)
    with pytest.raises(ValueError):
        annexa.alog_query("1.2.3.4' OR 1=1", Filters(), T0, T0, 1)


def test_alog_flows_maps_rows_in_utc(ch):
    ch.rows = [ch_row(minute=5, end=T0_UTC + timedelta(minutes=9)), ch_row(minute=1, proto="udp", dport=0),
               ch_row(minute=-1)]  # the last one is outside the window (clock rounding): dropped
    flows = annexa.alog_flows("192.168.88.1", Filters(), T0, T0 + timedelta(hours=1), 10, lambda f: True)
    assert len(flows) == 2
    first, second = flows
    assert first.start == T0 + timedelta(minutes=5) and first.end == T0 + timedelta(minutes=9)
    assert first.start.utcoffset() == timedelta(0) and annexa.fmt_time(first.start) == "30-11-2026 10:05:00"
    assert (first.proto, first.src, first.sport, first.pub, first.pport) == ("TCP", "100.64.0.10", 51234,
                                                                            "203.0.113.5", 40001)
    assert second.proto == "UDP" and second.dport is None and second.end is None
    _, params, ch_settings = ch.calls[0]
    # No per-query settings: a readonly=1 profile rejects them ("Setting max_execution_time is readonly").
    assert params["limit"] == 11 and ch_settings is None
    assert 1 <= ch.get_client.call_args.kwargs["send_receive_timeout"] <= 105
    kwargs = ch.get_client.call_args.kwargs
    assert kwargs["host"] == "127.0.0.1" and kwargs["port"] == 8123 and ch.closed


def test_alog_errors_are_friendly(ch, settings):
    def boom(*args, **kwargs):
        raise OSError("connection refused")

    ch.query = boom
    with pytest.raises(annexa.ComplianceError, match="Log server query failed: connection refused"):
        annexa.alog_flows("192.168.88.1", Filters(), T0, T0 + timedelta(hours=1), 10, lambda f: True)
    with pytest.raises(annexa.ComplianceError, match="timed out"):
        annexa.alog_flows("192.168.88.1", Filters(), T0, T0 + timedelta(hours=1), 10, lambda f: True,
                          deadline=0)
    settings.ICPANEL_CH_HOST = ""
    with pytest.raises(annexa.ComplianceError, match="Log server not configured"):
        annexa.alog_flows("192.168.88.1", Filters(), T0, T0 + timedelta(hours=1), 10, lambda f: True)


@pytest.mark.django_db
def test_search_dispatches_alog_with_attribution_and_truncation(ch):
    nas = make_nas(source="alog")
    assert make_nas(ip="192.168.88.2").annex_a_source == "ipfix"  # explicit source kept
    make_customer(1, nas)
    make_session("xyz.fsd.0001", nas.ip, "100.64.0.10", T0 - timedelta(hours=1))
    ch.rows = [ch_row(minute=3), ch_row(minute=2), ch_row(minute=1)]
    with mock.patch.object(annexa, "nfdump_flows", return_value=[]) as nfdump:
        rows, truncated = annexa.search(Filters(), T0, T0 + timedelta(hours=1), router=nas.ip, limit=2)
    nfdump.assert_not_called()
    assert truncated and len(rows) == 2
    assert rows[0][7] == "30-11-2026 10:03:00" and rows[0][8] == NOT_AVAILABLE
    assert rows[0][9] == "FSD-0001 / xyz.fsd.0001" and rows[0][6].startswith("TCP / ")
    assert ch.calls[0][1]["limit"] == 3


@pytest.mark.django_db
def test_router_sources_shown(admin_client, ch):
    make_nas(source="alog", name="core-a")
    make_nas(ip="192.168.88.2", source="ipfix", name="edge-b")
    for url in (reverse("compliance:home"), reverse("compliance:connection_logs")):
        body = admin_client.get(url).content.decode()
        assert "core-a" in body and "Log server</span>" in body and "IPFIX flows" in body


@pytest.mark.django_db
def test_log_pages_show_one_year_retention_note(admin_client):
    for name in ("compliance:home", "compliance:router_logs", "compliance:sessions"):
        assert "Logs are kept for at least 1 year" in admin_client.get(reverse(name)).content.decode()


@pytest.mark.django_db
def test_annex_b_district_country_and_search(admin_client):
    from customers.models import District
    from customers.services import fill_district

    nas = make_nas()
    make_customer(1, nas)
    make_customer(2, nas, cnic="35202-2222222-2")
    assert fill_district(District.objects.create(name="Faisalabad"), None) == 2
    assert CustomerVersion.objects.filter(snapshot__district="Faisalabad", valid_to__isnull=True).count() == 2
    body = admin_client.post(reverse("compliance:annex_b"), {"export": "csv"}).content.decode("utf-8-sig")
    assert body.splitlines()[0].endswith("City,District,Country,Latitude,Longitude,Type")
    assert ",Faisalabad,Pakistan," in body.splitlines()[1]

    def search(q):
        return [c.customer_id for c in admin_client.post(reverse("compliance:annex_b"), {"q": q}).context["matches"]]

    assert search("cust 2") == ["FSD-0002"]  # part of the name, any case
    assert search("3520222222222") == ["FSD-0002"]  # CNIC without dashes
    assert search("fsd-0001") == ["FSD-0001"]
    assert search("nobody") == []
    assert AuditLog.objects.filter(action="compliance.annex_b_search").count() == 4
    assert admin_client.post(reverse("compliance:annex_b"), {}).context["matches"] is None  # count only


@pytest.mark.django_db
def test_annex_b_opens_on_one_customer(admin_client):
    nas = make_nas()
    make_customer(1, nas)
    second = make_customer(2, nas, cnic="35202-2222222-2")
    response = admin_client.post(reverse("compliance:annex_b"), {"customer": second.pk})
    assert [c.customer_id for c in response.context["matches"]] == ["FSD-0002"]


@pytest.mark.django_db
def test_profile_links_to_annex_a_for_that_customer(admin_client):
    customer = make_customer(1, make_nas())
    html = admin_client.get(reverse("customers:profile", args=[customer.pk])).content.decode()
    assert reverse("compliance:connection_logs") in html and 'name="customer_id" value="FSD-0001"' in html
    response = admin_client.post(reverse("compliance:connection_logs"), {"customer_id": "FSD-0001", "window": "today"})
    assert response.status_code == 200 and response.context["form"].cleaned_data["customer_id"] == "FSD-0001"
