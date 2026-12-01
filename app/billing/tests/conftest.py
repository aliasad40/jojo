from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from django.contrib.auth.models import Group, User

from billing import services
from billing.seed import seed_item_types
from core.models import SiteSettings
from customers.models import Area, City, Customer, Package, Service
from radius.models import Nas

T0 = datetime(2026, 1, 10, 9, 0, tzinfo=UTC)


@pytest.fixture
def radius(monkeypatch):
    fake = MagicMock()
    monkeypatch.setattr(services, "_radius", lambda: fake)
    return fake


@pytest.fixture
def site(db):
    seed_item_types()
    return SiteSettings.load()


@pytest.fixture
def operator(db):
    user = User.objects.create_user("op1", password="x")
    user.groups.add(Group.objects.get_or_create(name="Operator")[0])
    return user


@pytest.fixture
def make_service(site):
    city = City.objects.create(code="FSD", name="Faisalabad")
    area = Area.objects.create(city=city, name="Madina Town")
    nas = Nas.objects.create(name="R1", ip="10.0.0.1", radius_secret="s")
    count = iter(range(1, 1000))

    def make(price="999.00"):
        n = next(count)
        customer = Customer.objects.create(
            customer_id=f"FSD-{n:04d}",
            name=f"Customer {n}",
            mobile="0300-1234567",
            cnic="35202-1234567-1",
            address="Street 1",
            area=area,
            city=city,
            latitude=Decimal("31.4"),
            longitude=Decimal("73.1"),
        )
        package = Package.objects.create(name=f"P{n}", download_mbps=10, upload_mbps=10, price=Decimal(price))
        return Service.objects.create(
            customer=customer, pppoe_username=f"xyz.fsd.{n:04d}", pppoe_password="p", package=package, nas=nas
        )

    return make
