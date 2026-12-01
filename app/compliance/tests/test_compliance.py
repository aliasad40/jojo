import gzip
import json
import tarfile
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from compliance import annexa
from compliance.annexa import ANNEX_A_COLUMNS, NOT_AVAILABLE, NOT_FOUND, PKT, Criteria, Flow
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
    rows, truncated = annexa.search("public_ip", "203.0.113.5", T0, T0 + timedelta(hours=1), port=40001)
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


@pytest.mark.parametrize("args", [
    ("public", "203.0.113.5 or any"),
    ("public", "203.0.113.5; rm -rf /"),
    ("dest", ""),
    ("public", "203.0.113.5", "80"),
    ("public", "203.0.113.5", 70000),
    ("public", "203.0.113.5", True),
    ("private", "100.64.0.10", 80),
    ("bogus", "1.1.1.1"),
])
def test_criteria_rejects_bad_input(args):
    with pytest.raises(ValueError):
        Criteria(*args)


def test_nfdump_filters_and_argv_type_check():
    assert Criteria("private", "100.64.0.10").nfdump_filter() == "src ip 100.64.0.10"
    assert Criteria("dest", "1.1.1.1").nfdump_filter() == "dst ip 1.1.1.1"
    assert Criteria("public", "203.0.113.5", 40001).nfdump_filter() == (
        "((src ip 203.0.113.5 and src port 40001) or (src xip 203.0.113.5 and src xport 40001))")
    with pytest.raises(TypeError):
        annexa.nfdump_argv("/x", T0, T0, "src ip 1.1.1.1 or any", 10)


@pytest.mark.django_db
def test_search_runs_nfdump_with_argv_list(dirs, monkeypatch):
    nas = make_nas()
    (dirs / "flow" / nas.ip / "2026/11/30").mkdir(parents=True)
    calls = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stderr="", stdout=(
            "2026-11-30 10:00:00.000, 2026-11-30 10:30:00.000, TCP, 100.64.0.10, 51234, 203.0.113.5, 40001, "
            "142.250.1.1, 443\n"))

    monkeypatch.setattr(annexa.subprocess, "run", fake_run)
    rows, _ = annexa.search("private_ip", "100.64.0.10", T0, T0 + timedelta(hours=2))
    assert len(calls) == 1 and len(rows) == 1
    argv, kwargs = calls[0]
    assert argv[:2] == ["nfdump", "-R"] and Path(argv[2]).parts[-3:] == ("2026", "11", "30")
    assert argv[argv.index("-t") + 1] == "2026/11/30.10:00:00-2026/11/30.12:00:00"
    assert argv[-1] == "src ip 100.64.0.10" and argv[argv.index("-o") + 1] == annexa.NFDUMP_FORMAT
    assert kwargs["timeout"] and kwargs["env"]["TZ"] == "Asia/Karachi"
    with pytest.raises(ValueError):
        annexa.search("private_ip", "100.64.0.10 or any", T0, T0 + timedelta(hours=1))
    assert len(calls) == 1
    with pytest.raises(annexa.ComplianceError):
        annexa.search("private_ip", "100.64.0.10", T0, T0 + timedelta(hours=25))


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
    response = admin_client.post(reverse("compliance:connection_logs"), {
        "kind": "cnic", "value": "35202-1234567-1", "start": "2026-11-30T09:00", "end": "2026-11-30T11:00",
        "export": "csv"})
    assert response.status_code == 200
    response = admin_client.post(reverse("compliance:connection_logs"), {
        "kind": "public_ip", "value": "203.0.113.5", "start": "2026-11-30T09:00", "end": "2026-11-30T11:00",
        "export": "csv"})
    body = response.content.decode("utf-8-sig").splitlines()
    assert body[0] == ",".join(ANNEX_A_COLUMNS) and len(body) == 2
    rows = list(AuditLog.objects.filter(action="compliance.annex_a_export").order_by("at", "pk"))
    assert [r.after["rows"] for r in rows] == [0, 1]
    assert rows[1].after["value"] == "203.0.113.5" and rows[1].after["format"] == "csv"


@pytest.mark.django_db
def test_search_screen_and_bad_window(admin_client, dirs):
    response = admin_client.post(reverse("compliance:connection_logs"), {
        "kind": "private_ip", "value": "100.64.0.10", "start": "2026-11-30T09:00", "end": "2026-12-01T10:00"})
    assert response.status_code == 200 and not AuditLog.objects.filter(action__startswith="compliance.").exists()
    response = admin_client.post(reverse("compliance:connection_logs"), {
        "kind": "private_ip", "value": "100.64.0.10", "start": "2026-11-30T09:00", "end": "2026-11-30T10:00"})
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
