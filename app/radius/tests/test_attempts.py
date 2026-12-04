"""Login Attempts page: typed password (PAP), reject reason, filters, =XX decoding, 90-day purge."""

from datetime import timedelta

import pytest
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from radius.models import RadCheck, RadPostAuth
from radius.views import _unescape

URL = reverse("radius:attempts")


def attempt(username, reply="Access-Reject", ago=timedelta(minutes=1), **kw):
    return RadPostAuth.objects.create(username=username, reply=reply, authdate=timezone.now() - ago, **kw)


def test_unescape_rlm_sql():
    assert _unescape("abc=21=40x") == "abc!@x"
    assert _unescape("=3D=C3=BC") == "=ü"
    assert _unescape("plain") == "plain"


@pytest.mark.django_db
def test_page_shows_password_and_reasons(login, make_customer):
    user = make_customer().service.pppoe_username
    RadCheck.objects.filter(username=user, attribute="Auth-Type").delete()  # behave as an active account
    attempt(user, passwd="Wrong=21Pass", auth_type="PAP", reason="pap: Cleartext password does not match")
    attempt(user, auth_type="MS-CHAP", reason="mschap: MS-CHAP2-Response is incorrect")
    attempt("nobody.0001", passwd="guess")
    attempt(user, auth_type="Reject")
    attempt(user, reason="You are already logged in - access denied")  # denied_msg, stored from Reply-Message
    attempt("icpanel-selftest", reply="Access-Accept")
    body = login("Operator").get(URL).content.decode()
    assert "Wrong!Pass" in body and "MS-CHAP, not sent" in body
    assert body.count("Wrong password") == 2
    assert "Unknown username (not a customer on this panel)" in body
    assert "Account not active" in body and "Already connected" in body
    assert "icpanel-selftest" not in body


@pytest.mark.django_db
def test_unknown_username_reasons_and_mac(login, make_customer):
    user = make_customer().service.pppoe_username
    unsynced = make_customer(cnic="35202-1234567-2", confirm=True).service.pppoe_username
    RadCheck.objects.filter(username=unsynced).delete()
    bound = make_customer(cnic="35202-1234567-3", confirm=True, mac_binding="AA:BB:CC:DD:EE:FF").service
    RadCheck.objects.filter(username=bound.pppoe_username, attribute="Auth-Type").delete()
    attempt(f" {user.upper()} ")
    attempt(unsynced)
    attempt(bound.pppoe_username, mac="")
    body = login("Operator").get(URL).content.decode()
    assert f"Username typed differently (did you mean {user})" in body
    assert "Customer exists but is not synced to RADIUS" in body
    assert "MAC binding set but router sent no Calling-Station-Id" in body


@pytest.mark.django_db
def test_filters_and_period(login):
    attempt("aa.0001", reply="Access-Accept")
    attempt("bb.0002")
    attempt("cc.0003", ago=timedelta(days=3))
    client = login("Operator")
    assert "cc.0003" not in client.get(URL).content.decode()  # default: last 24 hours
    assert "cc.0003" in client.get(URL, {"days": "7"}).content.decode()
    body = client.get(URL, {"result": "reject"}).content.decode()
    assert "bb.0002" in body and "aa.0001" not in body
    body = client.get(URL, {"user": "aa."}).content.decode()
    assert "aa.0001" in body and "bb.0002" not in body


@pytest.mark.django_db
def test_operator_only(login):
    assert login(None).get(URL).status_code in (302, 403)


@pytest.mark.django_db
def test_hygiene_purges_old_attempts():
    attempt("old.0001", ago=timedelta(days=91))
    attempt("new.0001", ago=timedelta(days=89))
    call_command("radius_hygiene")
    assert list(RadPostAuth.objects.values_list("username", flat=True)) == ["new.0001"]
