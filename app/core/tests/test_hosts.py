import pytest
from django.test import Client
from django.urls import reverse

NAT = "103.12.32.2:8081"  # a public IP:port NAT-forwarded to the server's :443; nginx passes it as the Host


@pytest.mark.django_db
def test_login_works_on_any_forwarded_ip_and_port(settings, django_user_model):
    settings.ALLOWED_HOSTS = ["10.0.0.2", "*"]
    django_user_model.objects.create_user("nat", password="Nat-Pass-12345")
    client = Client(enforce_csrf_checks=True, HTTP_HOST=NAT)
    url = reverse("core:login")
    assert client.get(url, secure=True).status_code == 200
    token = client.cookies["csrftoken"].value
    response = client.post(url, {"username": "nat", "password": "Nat-Pass-12345", "csrfmiddlewaretoken": token},
                           secure=True, HTTP_ORIGIN=f"https://{NAT}", HTTP_REFERER=f"https://{NAT}{url}")
    assert response.status_code == 302  # logged in: not 400 (host) and not 403 (CSRF)

    other = Client(enforce_csrf_checks=True, HTTP_HOST=NAT)  # a page of another site posting here is still refused
    other.get(url, secure=True)
    data = {"username": "nat", "password": "x", "csrfmiddlewaretoken": other.cookies["csrftoken"].value}
    refused = other.post(url, data, secure=True, HTTP_ORIGIN="https://evil.example")
    assert refused.status_code == 403
