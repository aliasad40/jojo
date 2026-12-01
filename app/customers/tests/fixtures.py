"""Shared fixtures for customers and radius tests (star-imported by each conftest)."""

import subprocess
from decimal import Decimal
from unittest import mock

import pytest
from django.contrib.auth.models import Group, User

from core.models import SiteSettings
from customers.models import Area, City, Customer, Package, Service
from customers.services import create_customer
from radius.models import Nas

SECRET = "s3cretXYZ"


@pytest.fixture(autouse=True)
def stub_urls(settings):
    settings.ROOT_URLCONF = "customers.tests.urls"
    settings.ICPANEL_SERVER_IP = "192.168.88.10"


@pytest.fixture
def make_user(db):
    def make(role=None):
        user = User.objects.create_user(f"user-{role or 'none'}-{User.objects.count()}", password="x")
        if role:
            user.groups.add(Group.objects.get_or_create(name=role)[0])
        return user

    return make


@pytest.fixture
def login(client, make_user):
    def as_role(role):
        client.force_login(make_user(role))
        return client

    return as_role


@pytest.fixture
def site(db):
    s = SiteSettings.load()
    s.short_code = "xyz"
    s.save()
    return s


@pytest.fixture
def city(db):
    return City.objects.create(code="FSD", name="Faisalabad")


@pytest.fixture
def area(city):
    return Area.objects.create(city=city, name="Madina Town")


@pytest.fixture
def package(db):
    return Package.objects.create(name="10 Mbps", download_mbps=10, upload_mbps=5, price=Decimal("2000"))


@pytest.fixture
def nas(db):
    n = Nas(name="core1", ip="10.0.0.1", routeros_version=7, radius_secret=SECRET)
    n.api_password = "apiPass123"
    n.save()
    return n


@pytest.fixture
def make_customer(site, city, area, package, nas, make_user):
    def make(cnic="35202-1234567-1", user=None, confirm=False, city_=None, area_=None, **service_kw):
        c = Customer(
            name="Ali Khan", mobile="0300-1234567", cnic=cnic, address="House 1", area=area_ or area,
            city=city_ or city, latitude=Decimal("31.418100"), longitude=Decimal("73.079100"),
        )
        s = Service(package=package, nas=nas, pppoe_password="Abc23456", **service_kw)
        return create_customer(c, s, user, confirm_duplicate=confirm)

    return make


def completed(stdout="", returncode=0):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr="")


@pytest.fixture
def run(monkeypatch):
    """Mock of subprocess.run as used by radius.services; default answer is an ACK."""
    fake = mock.Mock(return_value=completed("Received Disconnect-ACK Id 1"))
    monkeypatch.setattr("radius.services.subprocess.run", fake)
    return fake
