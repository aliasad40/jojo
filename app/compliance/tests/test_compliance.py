import ipaddress
import json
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

@pytest.fixture
def dirs(settings, tmp_path):
    for name in ("ARCHIVE", "INTEGRITY"):
        path = tmp_path / name.lower()
        path.mkdir()
        setattr(settings, f"ICPANEL_{name}_DIR", path)
    return tmp_path


def make_nas(ip="192.168.88.1", name=None):
    return Nas.objects.create(name=name or f"R-{ip}", ip=ip, routeros_version=7, radius_secret="s")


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


@pytest.fixture
def fake_alog(monkeypatch):
    """Stand-in for ClickHouse: {router ip: [Flow]}, router None = every router logged (Nas row or not). Filters
    reach it through keep() (Filters.matches), as the real query's pushed-down WHERE would; ordering and the
    limit + 1 read are the same."""
    store = {}

    def alog_flows(router, filters, start, end, limit, keep, newest_first=True, deadline=None):
        logged = [f for r, fs in store.items() if router in (None, r) for f in fs]
        found = [f for f in logged if start <= f.start <= end and keep(f)]
        return sorted(found, key=lambda f: f.start, reverse=newest_first)[:limit + 1], len(found) > limit

    monkeypatch.setattr(annexa, "alog_flows", alog_flows)
    return store


def test_annex_a_column_order():
    assert ANNEX_A_COLUMNS == [
        "Private IP", "Private Port", "Public IP", "Public Port", "Dest IP", "Dest Port", "Protocol / App",
        "Session Start Time", "Session End Time", "Subscriber / User ID", "CNIC/ID", "Address", "Phone No.",
    ]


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


@pytest.mark.django_db
def test_integrity_chain_and_tamper_detection(dirs):
    nas_ip = "192.168.88.1"
    day = timezone.localdate() - timedelta(days=1)
    start = datetime.combine(day, datetime.min.time(), tzinfo=PKT)
    make_session("u1", nas_ip, "100.64.0.10", start - timedelta(hours=2), start + timedelta(hours=1))

    call_command("integrity_run", date=day - timedelta(days=1))
    call_command("integrity_run")
    lines = manifest_path().read_text().splitlines()
    assert len(lines) == 2  # one radacct CSV per day
    csv_path = dirs / "integrity" / f"radacct-{day}.csv"
    assert "u1" in csv_path.read_text()
    assert json.loads(lines[0])["prev_hash"] == "0" * 64
    assert verify(manifest_path()) == []
    call_command("verify_integrity")

    call_command("integrity_run")  # idempotent
    assert len(manifest_path().read_text().splitlines()) == 2

    good = csv_path.read_bytes()
    csv_path.write_bytes(good + b"tampered\n")
    assert any("hash mismatch" in p for p in verify(manifest_path()))
    csv_path.write_bytes(good)

    edited = lines[:]
    entry = json.loads(edited[0])
    entry["size"] = 1
    edited[0] = json.dumps(entry, sort_keys=True)
    manifest_path().write_text("\n".join(edited) + "\n")
    assert any("line 2: hash chain broken" in p for p in verify(manifest_path()))


@pytest.mark.django_db
def test_integrity_anchor_detects_truncation_and_rewrite(dirs):
    from compliance.integrity import append_entries, reset_anchor

    day = timezone.localdate() - timedelta(days=1)
    call_command("integrity_run", date=day - timedelta(days=1))
    call_command("integrity_run", date=day)
    assert verify(manifest_path()) == []
    lines = manifest_path().read_text().splitlines()

    manifest_path().write_text(lines[0] + "\n")  # tail truncated: the chain itself is still valid
    assert any("truncated or rewritten" in p for p in verify(manifest_path()))
    assert any(f"missing from the manifest: {day}" in p for p in verify(manifest_path()))

    manifest_path().unlink()  # whole chain rewritten from scratch with one fake day
    append_entries(manifest_path(), [{"date": "2026-01-01", "file": "", "sha256": "", "size": 0}])
    assert any("truncated or rewritten" in p for p in verify(manifest_path()))

    manifest_path().write_text("")
    assert verify(manifest_path())  # empty manifest is not OK once a day was anchored
    reset_anchor("test")  # go-live cleanup
    assert verify(manifest_path()) == []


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
        (dirs / "integrity" / f"radacct-{d}.csv").write_text("x")
        stop = timezone.now() - timedelta(days=age)
        make_session(f"u{age}", nas_ip, "100.64.0.10", stop - timedelta(hours=1), stop)
        ages[age] = (dirs / "integrity" / f"radacct-{d}.csv",)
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
def test_search_export_is_audited(admin_client, dirs, fake_alog):
    nas = make_nas()
    fake_alog[nas.ip] = [flow(start=T0 + timedelta(seconds=5))]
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
def test_search_screen_and_bad_window(admin_client, dirs, fake_alog):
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
    make_customer(1, make_nas())
    job = ArchiveJob.objects.create(date_from=day, date_to=day)
    call_command("run_jobs")
    job.refresh_from_db()
    assert job.status == "done", job.error
    with tarfile.open(job.path, "r:zst") as tar:
        names = set(tar.getnames())
    assert {"radacct.csv", "customers-annex-b.csv", "customer-versions.json", "README.txt"} <= names
    assert not any(n.startswith(("flows/", "syslog/")) for n in names)


@pytest.mark.django_db
def test_archive_jobs_same_range_get_own_files(dirs):
    day = timezone.localdate() - timedelta(days=1)
    jobs = [ArchiveJob.objects.create(date_from=day, date_to=day) for _ in range(2)]
    call_command("run_jobs")
    paths = {ArchiveJob.objects.get(pk=j.pk).path for j in jobs}
    assert len(paths) == 2 and all(f"-{j.pk}.tar.zst" in " ".join(paths) for j in jobs)


@pytest.mark.django_db
def test_run_jobs_fails_stale_running_job_and_exits_non_zero(dirs):
    from django.core.management.base import CommandError

    from compliance.archive import archive_paths

    day = timezone.localdate() - timedelta(days=1)
    stale = ArchiveJob.objects.create(date_from=day, date_to=day, status="running")
    fresh = ArchiveJob.objects.create(date_from=day, date_to=day, status="running")
    ArchiveJob.objects.filter(pk=stale.pk).update(created_at=timezone.now() - timedelta(hours=7))
    part = archive_paths(stale)[1]
    part.write_bytes(b"half")
    with pytest.raises(CommandError):
        call_command("run_jobs")
    stale.refresh_from_db()
    fresh.refresh_from_db()
    assert stale.status == "failed" and not part.exists() and fresh.status == "running"


@pytest.mark.django_db
def test_run_jobs_exits_non_zero_on_build_failure(dirs):
    from django.core.management.base import CommandError

    day = timezone.localdate() - timedelta(days=1)
    job = ArchiveJob.objects.create(date_from=day, date_to=day)
    with mock.patch("compliance.management.commands.run_jobs.build_archive", side_effect=OSError("disk full")):
        with pytest.raises(CommandError):
            call_command("run_jobs")
    job.refresh_from_db()
    assert job.status == "failed" and "disk full" in job.error


@pytest.mark.django_db
def test_archive_download_uses_x_accel_redirect(dirs, settings, client, django_user_model):
    from django.contrib.auth.models import Group

    from core.roles import COMPLIANCE

    settings.DEBUG = False
    day = timezone.localdate() - timedelta(days=1)
    job = ArchiveJob.objects.create(date_from=day, date_to=day)
    call_command("run_jobs")
    job.refresh_from_db()
    user = django_user_model.objects.create_user("comp", password="x")
    user.groups.add(Group.objects.get(name=COMPLIANCE))
    client.force_login(user)
    resp = client.get(reverse("compliance:archive_download", args=[job.pk]))
    assert resp.status_code == 200
    assert resp["X-Accel-Redirect"] == f"/protected-archives/icpanel-archive-{day}-{day}-{job.pk}.tar.zst"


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


# ---------------------------------------------------------------- latest view, filters, sort, exports


@pytest.fixture
def three_flows(dirs, fake_alog):
    """User 1 owns 100.64.0.10; 100.64.0.20 has no session. Dest ports identify the flows."""
    nas = make_nas()
    make_customer(1, nas)
    make_session("xyz.fsd.0001", nas.ip, "100.64.0.10", T0 - timedelta(hours=1))
    seed_port_map()
    fake_alog[nas.ip] = [
        flow(start=T0 + timedelta(seconds=5)),
        flow(start=T0 + timedelta(seconds=7), proto="UDP", sport=5353, dst="8.8.8.8", dport=53, pport=40002),
        flow(start=T0 + timedelta(seconds=9), src="100.64.0.20", sport=6000, dst="1.1.1.1", dport=80,
             pub="203.0.113.6", pport=40003),
    ]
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
def test_router_filter(dirs, three_flows, fake_alog):
    other = make_nas("192.168.89.1")
    fake_alog[other.ip] = [flow(router=other.ip, start=T0 + timedelta(minutes=1), src="100.64.0.30", sport=7000,
                                dst="9.9.9.9", dport=853, pub="203.0.113.7", pport=40004)]
    window = (T0, T0 + timedelta(hours=1))
    assert sorted(dports(annexa.search(Filters(), *window)[0])) == [53, 80, 443, 853]
    assert dports(annexa.search(Filters(), *window, router=other.ip)[0]) == [853]
    assert dports(annexa.search(Filters(), *window, router="10.9.9.9")[0]) == []


@pytest.mark.django_db
def test_deleted_nas_still_searched(dirs, fake_alog):
    """A NAS deleted (or re-addressed) after logging: its flows and radacct sessions still count."""
    nas = make_nas("192.168.90.1")
    make_customer(1, nas)
    make_session("xyz.fsd.0001", nas.ip, "100.64.0.10", T0 - timedelta(hours=1))
    fake_alog[nas.ip] = [flow(router=nas.ip, start=T0 + timedelta(minutes=1))]
    nas.delete()
    window = (T0, T0 + timedelta(hours=1))
    rows, _ = annexa.search(Filters(), *window)
    assert [r[9] for r in rows] == ["FSD-0001 / xyz.fsd.0001"]
    rows, _ = annexa.search(Filters(), *window, identity={"username": "xyz.fsd.0001"})
    assert dports(rows) == [443]
    assert dports(annexa.search(Filters(), *window, router="192.168.90.1")[0]) == [443]


@pytest.mark.django_db
def test_latest_view_by_default(admin_client, dirs, fake_alog):
    """GET with no input: last hour, all routers, newest first."""
    now = timezone.now()
    r1, r2 = make_nas("192.168.88.1"), make_nas("192.168.89.1")
    customer = make_customer(1, r1)
    make_session("xyz.fsd.0001", r1.ip, "100.64.0.10", now - timedelta(hours=3))
    fake_alog[r1.ip] = [
        flow(start=now - timedelta(hours=2), dport=81),  # too old
        flow(start=now - timedelta(minutes=50), dport=82),
        flow(start=now - timedelta(minutes=5), src="100.64.0.99", dport=83),
    ]
    fake_alog[r2.ip] = [flow(router=r2.ip, start=now - timedelta(minutes=20), proto="UDP", src="100.64.0.50",
                             dst="8.8.8.8", dport=84)]
    response = admin_client.get(reverse("compliance:connection_logs"))
    assert response.status_code == 200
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
    monkeypatch.setattr(annexa, "alog_flows", lambda *a, **k: pytest.fail("the log server must not be queried"))
    response = admin_client.post(reverse("compliance:connection_logs"), data)
    assert response.status_code == 200 and response.context["form"].errors
    assert not AuditLog.objects.filter(action__startswith="compliance.").exists()


@pytest.mark.django_db
def test_presets_set_the_window(admin_client, dirs, fake_alog):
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
           dst="142.250.1.1", dport=443, end=None, router="192.168.88.1"):
    return (T0_UTC + timedelta(minutes=minute), proto, ipaddress.IPv4Address(src), sport, ipaddress.IPv4Address(pub),
            pport, ipaddress.IPv4Address(dst), dport, end, ipaddress.IPv4Address(router))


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
    flows, truncated = annexa.alog_flows("192.168.88.1", Filters(), T0, T0 + timedelta(hours=1), 10, lambda f: True)
    assert len(flows) == 2 and not truncated
    assert all(f.router == "192.168.88.1" for f in flows)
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
    nas = make_nas()
    make_customer(1, nas)
    make_session("xyz.fsd.0001", nas.ip, "100.64.0.10", T0 - timedelta(hours=1))
    ch.rows = [ch_row(minute=3), ch_row(minute=2), ch_row(minute=1)]
    rows, truncated = annexa.search(Filters(), T0, T0 + timedelta(hours=1), router=nas.ip, limit=2)
    assert truncated and len(rows) == 2
    assert rows[0][7] == "30-11-2026 10:03:00" and rows[0][8] == NOT_AVAILABLE
    assert rows[0][9] == "FSD-0001 / xyz.fsd.0001" and rows[0][6].startswith("TCP / ")
    assert ch.calls[0][1]["limit"] == 3
    with pytest.raises(annexa.ComplianceError):
        annexa.search(Filters(), T0, T0 + timedelta(hours=25))


@pytest.mark.django_db
def test_unattributed_filter_still_flags_truncation(ch):
    """ClickHouse read limit + 1 rows; dropping attributed ones in Python must not hide that the read was cut."""
    nas = make_nas()
    make_customer(1, nas)
    make_session("xyz.fsd.0001", nas.ip, "100.64.0.10", T0 - timedelta(hours=1))
    ch.rows = [ch_row(minute=3), ch_row(minute=2, src="100.64.0.99"), ch_row(minute=1)]
    rows, truncated = annexa.search(Filters(unattributed=True), T0, T0 + timedelta(hours=1), limit=2)
    assert [r[0] for r in rows] == ["100.64.0.99"] and truncated
    ch.rows = ch.rows[:2]
    assert annexa.search(Filters(unattributed=True), T0, T0 + timedelta(hours=1), limit=2)[1] is False


@pytest.mark.django_db
def test_all_routers_query_is_not_limited_to_current_nas(ch):
    """No router picked: one query with no router_ip predicate, so a deleted / re-addressed NAS stays searchable."""
    ch.rows = [ch_row(minute=1, router="10.20.30.1")]  # no Nas row for this router
    rows, truncated = annexa.search(Filters(), T0, T0 + timedelta(hours=1))
    sql, params, _ = ch.calls[0]
    assert len(ch.calls) == 1 and "router_ip =" not in sql and "router" not in params
    assert len(rows) == 1 and rows[0][9] == NOT_FOUND and not truncated


@pytest.mark.django_db
def test_session_history_lists_users_to_pick(admin_client):
    nas = make_nas()
    make_customer(1, nas)
    make_session("xyz.fsd.0001", nas.ip, "100.64.0.10", T0, T0 + timedelta(hours=1))
    url = reverse("compliance:sessions")
    body = admin_client.get(url).content.decode()
    assert 'list="session-users"' in body
    assert '<option value="xyz.fsd.0001" label="Cust 1 · FSD-0001">' in body
    page = admin_client.get(url, {"username": "xyz.fsd.0001"}).context["page"]
    assert [s.username for s in page] == ["xyz.fsd.0001"]


@pytest.mark.django_db
def test_log_pages_show_one_year_retention_note(admin_client):
    for name in ("compliance:home", "compliance:sessions"):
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


@pytest.mark.django_db
def test_inspection_report_saves_and_reloads(admin_client, client, django_user_model):
    url = reverse("compliance:inspection_report")
    html = admin_client.get(url).content.decode()
    assert 'data-table="annexA"' in html and 'id="pta-defaults"' in html and "js/inspection.js" in html
    data = {"fields": {"company": "KK Networks", "district": "Faisalabad"}, "tables": {"t2": [["a", "b", "c", "d"]]},
            "checklist": {"a1": True}, "done": {"step1": True}}
    response = admin_client.post(url, json.dumps(data), content_type="application/json")
    assert response.status_code == 200 and "saved" in response.json()
    assert admin_client.get(url).context["report"].data == data
    log = AuditLog.objects.get(action="compliance.inspection_report_save")
    assert log.after == {"rows": {"t2": 1}, "done": {"step1": True}}  # counts only, no customer data in the log
    assert admin_client.post(url, "[1]", content_type="application/json").status_code == 400
    assert admin_client.post(url, "{bad", content_type="application/json").status_code == 400
    assert admin_client.post(url, json.dumps({"x": "y" * 600_000}), content_type="application/json").status_code == 413

    client.force_login(django_user_model.objects.create_user("op", password="Operator-Pass-1"))
    assert client.get(url).status_code == 403  # Admin and Compliance only


@pytest.mark.django_db
def test_inspection_report_pdf(admin_client, client, django_user_model, monkeypatch):
    import sys
    import types

    from compliance import inspection

    url = reverse("compliance:inspection_report")
    page = admin_client.get(url).content.decode()
    assert 'id="pta-tables"' in page and 'id="pta-pdf"' in page and "pta-print" not in page
    data = {"fields": {"company": "KK <Networks>", "kmz": "No"}, "checklist": {"a1": True, "b1": "yes"},
            "tables": {"t2": [["Faisalabad", "City", None], "junk"],
                       "t9": [["AAA", "Own", "x", "y", "z", "w", "extra"]]}}
    admin_client.post(url, json.dumps(data), content_type="application/json")

    seen = {}

    class FakeHTML:
        def __init__(self, string):
            seen["html"] = string

        def write_pdf(self):
            return b"%PDF-fake"

    monkeypatch.setitem(sys.modules, "weasyprint", types.SimpleNamespace(HTML=FakeHTML))
    response = admin_client.get(reverse("compliance:inspection_report_pdf"))
    assert response.content == b"%PDF-fake" and response["Content-Type"] == "application/pdf"
    assert response["Content-Disposition"].startswith('attachment; filename="PTA-Inspection-Report-')
    html = seen["html"]
    assert "@page checklist" in html and 'class="pta-page pta-checklist"' in html and "counter(pages)" in html
    assert "<strong>KK &lt;Networks&gt;</strong>" in html  # escaped
    assert html.count('<span class="pta-box">✓</span>') == 1  # only a real True ticks
    assert "<td>Faisalabad</td><td>City</td><td></td><td></td>" in html  # None and missing cells are blank
    assert "<input" not in html and "<textarea" not in html and "sample-banner" not in html
    assert "Office No. 123" not in html  # sample rows are placeholders, never printed
    assert AuditLog.objects.filter(action="compliance.inspection_report_pdf").count() == 1

    state = inspection.report_state(data, {})
    assert state["tables"]["t2"] == [["Faisalabad", "City", "", ""], ["", "", "", ""]]
    assert state["tables"]["t9"] == [["AAA", "Own", "x", "y", "z", "w"]]  # cut to the columns
    assert len(state["tables"]["t8"]) == len(inspection.TABLES["t8"]["rows"])  # never saved: blank sample rows
    fresh = inspection.report_state({}, {"company": "KK", "district": "FSD", "address": "Plaza"})
    assert fresh["fields"] == {"company": "KK", "district": "FSD"} and fresh["tables"]["t1"][0][:2] == ["Plaza", "FSD"]
    head = inspection.header_rows(inspection.TABLES["t9"])
    assert len(head) == 2 and ("In case of Own BRAS / AAA Server", 1, 2) in head[0] and head[0][0] == ("S.No", 2, 1)

    client.force_login(django_user_model.objects.create_user("op2", password="Operator-Pass-1"))
    assert client.get(reverse("compliance:inspection_report_pdf")).status_code == 403


@pytest.mark.django_db
def test_inspection_report_fill_takes_two_customers(admin_client, monkeypatch):
    nas = make_nas()
    first, second = make_customer(1, nas), make_customer(2, nas, cnic="35202-2222222-2")

    def row(pk, port):
        r = annexa.AnnexRow(["100.64.0.10", port, *[""] * 11])
        r.customer_pk = pk
        return r

    rows = [row(None, "1"), row(first.pk, "2"), row(first.pk, "3"), row(second.pk, "4"), row(first.pk, "5")]
    monkeypatch.setattr(annexa, "search", lambda *a, **kw: (rows, False))
    j = admin_client.post(reverse("compliance:inspection_report_fill")).json()
    assert [r[1] for r in j["annex_a"]] == ["2", "4"]  # unattributed and repeat customers skipped
    assert [r[0] for r in j["annex_b"]] == ["FSD-0001", "FSD-0002"] and len(j["annex_b"][0]) == 13
    assert j["annex_b"][0][-1] == first.type
    assert AuditLog.objects.filter(action="compliance.inspection_report_fill").count() == 1
    assert admin_client.get(reverse("compliance:inspection_report_fill")).status_code == 405

    rows[:] = [row(None, "1"), row(first.pk, "2"), row(None, "3"), row(first.pk, "5")]  # one customer only
    j = admin_client.post(reverse("compliance:inspection_report_fill")).json()
    assert [r[1] for r in j["annex_a"]] == ["2", "5"] and [r[0] for r in j["annex_b"]] == ["FSD-0001"]
    rows[:] = [row(first.pk, "2")]  # a single connection: one line, nothing invented
    assert len(admin_client.post(reverse("compliance:inspection_report_fill")).json()["annex_a"]) == 1
