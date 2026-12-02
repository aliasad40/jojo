"""New-customer wizard (drafts), private CNIC pictures and the list's Incomplete tab."""

import sys
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace
from unittest import mock

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from core.models import AuditLog
from customers.models import Area, City, Customer, CustomerVersion
from customers.services import create_from_draft

BASIC = {"name": "Sara Ahmed", "mobile": "0321-7654321", "alt_contact": "", "email": "", "cnic": "3310076543212",
         "type": "Residential", "ntn": ""}


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    return tmp_path


def _png():
    buf = BytesIO()
    Image.new("RGB", (8, 8), "white").save(buf, "PNG")
    return SimpleUploadedFile("front.png", buf.getvalue(), content_type="image/png")


def _pdf():
    return SimpleUploadedFile("back.pdf", b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n", content_type="application/pdf")


def _step(pk, n):
    return reverse("customers:draft_step", args=[pk, n])


def _address(city, area, **extra):
    return {"city": city.pk, "area": area.pk, "address": "Street 5", "coordinates": "31.41817110, 73.07910730",
            **extra}


def _service(package, nas, **extra):
    return {"package": package.pk, "nas": nas.pk, "pppoe_password": "Kq7mZp2x", "mac_binding": "aa-bb-cc-dd-ee-ff",
            "static_ip": "", **extra}


def _ready_draft(client, city, area, package, nas, **basic):
    """Walk steps 1-3; returns the draft's pk (the review step is next)."""
    response = client.post(reverse("customers:create"), {**BASIC, **basic})
    pk = Customer.objects.latest("pk").pk
    assert response.status_code == 302 and response.url == _step(pk, 2)
    assert client.post(_step(pk, 2), _address(city, area)).url == _step(pk, 3)
    assert client.post(_step(pk, 3), {**_service(package, nas), "cnic_front": _png(), "cnic_back": _pdf()}).url \
        == _step(pk, 4)
    return pk


@pytest.mark.django_db
def test_wizard_step_by_step(login, site, city, area, package, nas, media):
    client = login("Operator")
    assert client.get(reverse("customers:create")).status_code == 200
    pk = _ready_draft(client, city, area, package, nas)

    draft = Customer.objects.get(pk=pk)
    assert draft.status == "draft" and draft.customer_id is None
    assert draft.mobile == "03217654321" and draft.cnic == "33100-7654321-2"  # normalised on save
    assert draft.latitude == Decimal("31.41817110") and draft.longitude == Decimal("73.07910730")
    assert draft.draft_data["service"]["mac_binding"] == "AA:BB:CC:DD:EE:FF"
    # Private, random names; content decides the extension.
    assert draft.cnic_front.name.startswith("kyc/") and draft.cnic_front.name.endswith(".png")
    assert draft.cnic_back.name.endswith(".pdf") and "back" not in draft.cnic_back.name
    assert (media / draft.cnic_front.name).exists()
    assert Customer.registered.count() == 0 and not CustomerVersion.objects.exists()

    review = client.get(_step(pk, 4))
    assert f"Draft #{pk}".encode() in review.content
    assert b"https://www.google.com/maps?q=31.41817110,73.07910730" in review.content

    response = client.post(_step(pk, 4), {"action": "create"})
    customer = Customer.objects.get(pk=pk)
    assert response.status_code == 302 and response.url == reverse("customers:profile", args=[pk])
    assert customer.customer_id == "FSD-0001" and customer.status == "active" and customer.draft_data == {}
    assert customer.service.pppoe_username == "xyz.fsd.0001" and customer.service.status == "disabled"
    assert customer.versions.count() == 1 and AuditLog.objects.filter(action="customer.create").exists()
    assert AuditLog.objects.filter(action="customer.draft_save").count() == 3
    # Once created, the wizard URLs lead to the profile.
    assert client.get(_step(pk, 4)).url == reverse("customers:profile", args=[pk])


@pytest.mark.django_db
def test_draft_persists_and_resumes(login, site, city, area, package, nas):
    client = login("Operator")
    client.post(reverse("customers:create"), BASIC)
    pk = Customer.objects.get().pk
    other = login("Operator")  # a new session / another operator
    assert other.get(reverse("customers:draft_resume", args=[pk])).url == _step(pk, 2)
    assert other.get(_step(pk, 4)).url == _step(pk, 2)  # steps cannot be skipped
    step1 = other.get(_step(pk, 1))
    assert step1.context["form"]["name"].value() == "Sara Ahmed"
    other.post(_step(pk, 2), _address(city, area))
    assert other.get(reverse("customers:draft_resume", args=[pk])).url == _step(pk, 3)
    assert other.get(reverse("customers:profile", args=[pk])).url == reverse("customers:draft_resume", args=[pk])


@pytest.mark.django_db
def test_step_validation(login, site, city, area, package, nas):
    client = login("Operator")
    bad = {**BASIC, "mobile": "0400-1234567", "cnic": "35202-12345671", "type": "Corporate"}
    response = client.post(reverse("customers:create"), bad)
    assert response.status_code == 200 and not Customer.objects.exists()
    assert {"mobile", "cnic", "ntn"} <= set(response.context["form"].errors)

    client.post(reverse("customers:create"), BASIC)
    pk = Customer.objects.get().pk
    lhr = City.objects.create(code="LHR", name="Lahore")
    gulberg = Area.objects.create(city=lhr, name="Gulberg")
    response = client.post(_step(pk, 2), _address(city, gulberg, coordinates="40.1, 74.4"))
    assert response.status_code == 200
    assert {"area", "coordinates"} <= set(response.context["form"].errors)
    assert Customer.objects.get().city is None

    # Pasted from Google Maps: 15 decimals, rounded to the 8 the model keeps.
    client.post(_step(pk, 2), _address(city, area, coordinates="31.559527677577364, 74.40083746190392"))
    saved = Customer.objects.get()
    assert (saved.latitude, saved.longitude) == (Decimal("31.55952768"), Decimal("74.40083746"))
    assert client.get(_step(pk, 2)).context["form"]["coordinates"].value() == "31.55952768, 74.40083746"
    response = client.post(_step(pk, 3), _service(package, nas, pppoe_password="a b"))
    assert response.status_code == 200
    assert {"cnic_front", "cnic_back"} <= set(response.context["kform"].errors)
    assert "pppoe_password" in response.context["sform"].errors
    fake = SimpleUploadedFile("cnic.pdf", b"<html>not a pdf</html>", content_type="application/pdf")
    response = client.post(_step(pk, 3), {**_service(package, nas), "cnic_front": fake, "cnic_back": _pdf()})
    assert "cnic_front" in response.context["kform"].errors and not Customer.objects.get().cnic_back


@pytest.mark.django_db
def test_id_only_on_create_and_gapless(login, site, city, area, package, nas):
    client = login("Operator")
    abandoned = _ready_draft(client, city, area, package, nas)
    second = _ready_draft(client, city, area, package, nas, cnic="3310011111112")
    client.post(_step(second, 4), {"action": "create"})
    assert Customer.objects.get(pk=second).customer_id == "FSD-0001"  # the abandoned draft took no number
    assert Customer.objects.get(pk=abandoned).customer_id is None
    client.post(_step(abandoned, 4), {"action": "create"})
    assert Customer.objects.get(pk=abandoned).customer_id == "FSD-0002"
    with pytest.raises(ValidationError):  # a double submit cannot create it twice
        create_from_draft(Customer.objects.get(pk=abandoned), None, None)


@pytest.mark.django_db
def test_review_revalidates_service(login, site, city, area, package, nas, make_customer):
    client = login("Operator")
    pk = _ready_draft(client, city, area, package, nas)
    Customer.objects.filter(pk=pk).update(draft_data={"service": {**_service(package, nas), "static_ip": "100.64.0.9"}})
    make_customer(cnic="35202-9999999-1", static_ip="100.64.0.9")  # someone took the IP meanwhile
    response = client.post(_step(pk, 4), {"action": "create"})
    assert response.status_code == 200 and response.context["errors"]
    assert Customer.objects.get(pk=pk).is_draft


@pytest.mark.django_db
def test_duplicate_cnic_confirmed_on_step1(login, site, city, area, package, nas, make_customer):
    make_customer(cnic="33100-7654321-2")
    client = login("Operator")
    response = client.post(reverse("customers:create"), BASIC)
    assert response.status_code == 200 and response.context["duplicates"]
    assert b"Same person, second connection" in response.content
    pk = _ready_draft(client, city, area, package, nas, confirm_second_connection="on")
    client.post(_step(pk, 4), {"action": "create"})
    assert Customer.objects.get(pk=pk).customer_id == "FSD-0002"
    assert AuditLog.objects.get(action="customer.second_connection_confirmed").after["existing"] == ["FSD-0001"]


@pytest.mark.django_db
def test_create_and_activate(login, site, city, area, package, nas, monkeypatch):
    fake = SimpleNamespace(activate_service=mock.Mock(return_value=SimpleNamespace(number="INV-2026-000001")))
    monkeypatch.setitem(sys.modules, "billing.services", fake)
    client = login("Operator")
    pk = _ready_draft(client, city, area, package, nas)
    response = client.post(_step(pk, 4), {"action": "activate", "installation_fee": "1500", "security_deposit": ""})
    assert response.status_code == 302
    args, kwargs = fake.activate_service.call_args
    assert args[0].customer_id == pk
    assert kwargs["extra_lines"] == [("INST", "Installation fee", Decimal("1500.00"))]


@pytest.mark.django_db
def test_drafts_excluded_from_list_and_counts(login, site, city, area, package, nas, make_customer):
    make_customer()
    client = login("Operator")
    client.post(reverse("customers:create"), {**BASIC, "name": "Draft Person"})
    response = client.get(reverse("customers:list"))
    assert response.context["total"] == 1 and response.context["draft_count"] == 1
    assert b"Draft Person" not in response.content
    assert b"Draft Person" not in client.get(reverse("customers:list"), {"q": "Draft"}).content
    incomplete = client.get(reverse("customers:list"), {"status": "draft", "q": "Draft"})
    assert b"Draft Person" in incomplete.content and b"Ali Khan" not in incomplete.content
    assert list(Customer.registered.values_list("name", flat=True)) == ["Ali Khan"]


@pytest.mark.django_db
def test_area_options_filtered_by_city(login, city, area):
    lhr = City.objects.create(code="LHR", name="Lahore")
    Area.objects.create(city=lhr, name="Gulberg")
    content = login("Operator").get(reverse("customers:areas"), {"city": city.pk}).content
    assert b"Madina Town" in content and b"Gulberg" not in content


@pytest.mark.django_db
def test_profile_maps_link_from_coordinates(login, make_customer):
    customer = make_customer()
    customer.refresh_from_db()
    assert customer.maps_url == "https://www.google.com/maps?q=31.41810000,73.07910000"
    profile = login("Compliance").get(reverse("customers:profile", args=[customer.pk]))
    assert customer.maps_url.encode() in profile.content and b"Open in Google Maps" in profile.content


@pytest.mark.django_db
def test_kyc_file_is_private(client, login, make_user, make_customer):
    customer = make_customer()
    customer.cnic_front.save("cnic.png", _png(), save=True)
    url = reverse("customers:kyc", args=[customer.pk, "front"])
    assert client.get(url).status_code == 302  # login required
    client.force_login(make_user())  # no role
    assert client.get(url).status_code == 403
    assert not AuditLog.objects.filter(action="customer.kyc_view").exists()
    for role in ("Operator", "Compliance", "Admin"):
        response = login(role).get(url)
        assert response.status_code == 200 and response["Content-Type"] == "image/png"
        assert response["Content-Disposition"].startswith("inline")
        assert response["X-Content-Type-Options"] == "nosniff"
        assert b"".join(response.streaming_content).startswith(b"\x89PNG")
    assert AuditLog.objects.filter(action="customer.kyc_view", object_id=str(customer.pk)).count() == 3
    customer.cnic_back.save("back.pdf", _pdf(), save=True)
    pdf = login("Operator").get(reverse("customers:kyc", args=[customer.pk, "back"]))
    assert pdf["Content-Type"] == "application/pdf" and pdf["Content-Disposition"].startswith("attachment")
    b"".join(pdf.streaming_content)
    pdf.close()  # releases the file handle (Windows cannot delete an open file)
    customer.cnic_back.delete(save=True)
    assert login("Operator").get(reverse("customers:kyc", args=[customer.pk, "back"])).status_code == 404
    assert login("Operator").get(reverse("customers:kyc", args=[customer.pk, "other"])).status_code == 404
    assert not customer.cnic_front.url.startswith("/media/branding/")


@pytest.mark.django_db(transaction=True)
def test_discard_draft_deletes_it_and_its_cnic_pictures(admin_client, media):
    draft = Customer.objects.create(name="Left halfway", mobile="03001112222", cnic="35202-1111111-1",
                                    status=Customer.STATUS_DRAFT, cnic_front=_png())
    path = media / draft.cnic_front.name
    assert path.exists()
    url = reverse("customers:draft_discard", args=[draft.pk])
    assert admin_client.get(url).status_code == 405  # POST only
    response = admin_client.post(url)
    assert response.status_code == 302 and response["Location"].endswith("?status=draft")
    assert not Customer.objects.filter(pk=draft.pk).exists() and not path.exists()
    assert AuditLog.objects.filter(action="customer.draft_discard").exists()


@pytest.mark.django_db
def test_discard_refuses_registered_customers(admin_client):
    city = City.objects.create(code="FSD", name="Faisalabad")
    real = Customer.objects.create(customer_id="FSD-0001", name="Real", mobile="03001112222", cnic="35202-1111111-1",
                                   address="x", area=Area.objects.create(city=city, name="A"), city=city,
                                   latitude=Decimal("31.4"), longitude=Decimal("73.0"), status="active")
    assert admin_client.post(reverse("customers:draft_discard", args=[real.pk])).status_code == 404
    assert Customer.objects.filter(pk=real.pk).exists()


def test_kyc_rejects_huge_pixel_count():
    from customers.validators import validate_kyc_file

    buf = BytesIO()
    Image.new("1", (8000, 6000)).save(buf, "PNG")  # 48 MP but a tiny file
    with pytest.raises(ValidationError, match="40 megapixels"):
        validate_kyc_file(SimpleUploadedFile("big.png", buf.getvalue(), content_type="image/png"))


@pytest.mark.django_db
def test_purge_drafts_removes_old_drafts_and_orphan_files(media):
    import os
    from datetime import timedelta
    from io import StringIO

    from django.core.management import call_command
    from django.utils import timezone

    old = Customer.objects.create(name="Old", mobile="03001112222", cnic="35202-1111111-1",
                                  status=Customer.STATUS_DRAFT, cnic_front=_png(),
                                  created_at=timezone.now() - timedelta(days=31))
    fresh = Customer.objects.create(name="Fresh", mobile="03001112223", cnic="35202-1111111-2",
                                    status=Customer.STATUS_DRAFT, cnic_front=_png())
    old_file = media / old.cnic_front.name
    orphan = media / "kyc" / "orphan.png"
    orphan.write_bytes(b"x")
    two_days_ago = timezone.now().timestamp() - 2 * 86400
    os.utime(orphan, (two_days_ago, two_days_ago))
    out = StringIO()
    call_command("purge_drafts", stdout=out)
    assert "Purged 1 draft(s) and 1 orphaned" in out.getvalue()
    assert not Customer.objects.filter(pk=old.pk).exists() and Customer.objects.filter(pk=fresh.pk).exists()
    assert not old_file.exists() and not orphan.exists() and (media / fresh.cnic_front.name).exists()
    assert AuditLog.objects.filter(action="customer.draft_purge").exists()


def test_address_form_district_and_city_defaults(site, city):
    from customers.forms import AddressForm
    from customers.models import District

    form = AddressForm(instance=Customer())
    assert not form.fields["district"].required  # no districts yet: nothing to choose
    lahore = District.objects.create(name="Lahore")
    site.city = city
    site.save()
    form = AddressForm(instance=Customer())
    assert form.fields["district"].disabled and form.initial["district"] == lahore.pk  # the only one, fixed
    assert form.initial["city"] == city.pk  # company's city
    fsd = District.objects.create(name="Faisalabad")
    site.district = fsd
    site.save()
    form = AddressForm(instance=Customer())
    assert not form.fields["district"].disabled and form.fields["district"].required
    assert form.initial["district"] == fsd.pk  # several: a list, company's district selected
    assert Customer().country == "Pakistan"
