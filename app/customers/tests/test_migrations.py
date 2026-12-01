import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [("customers", "0001_initial")]
AFTER = [("customers", "0002_draft_kyc_coordinates")]


def _migrate(target):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(target)
    return executor.loader.project_state(target).apps


@pytest.mark.django_db(transaction=True)
def test_0002_removes_dash_from_stored_mobiles_and_back():
    try:
        apps = _migrate(BEFORE)
        City, Area, Customer = (apps.get_model("customers", m) for m in ("City", "Area", "Customer"))
        city = City.objects.create(code="FSD", name="Faisalabad")
        area = Area.objects.create(city=city, name="Madina Town")
        common = {"name": "A", "cnic": "35202-1234567-1", "address": "x", "area": area, "city": city,
                  "latitude": "31.4", "longitude": "73.0"}
        Customer.objects.create(customer_id="FSD-0001", mobile="0300-1234567", **common)
        Customer.objects.create(customer_id="FSD-0002", mobile="03211234567", **common)

        apps = _migrate(AFTER)
        mobiles = list(apps.get_model("customers", "Customer").objects.order_by("pk").values_list("mobile", flat=True))
        assert mobiles == ["03001234567", "03211234567"]

        apps = _migrate(BEFORE)
        mobiles = list(apps.get_model("customers", "Customer").objects.order_by("pk").values_list("mobile", flat=True))
        assert mobiles == ["0300-1234567", "0321-1234567"]
    finally:
        _migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())
