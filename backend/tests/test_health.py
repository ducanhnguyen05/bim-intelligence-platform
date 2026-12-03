import pytest
from django.test import Client


@pytest.mark.django_db
def test_health_is_public_and_json():
    r = Client().get("/api/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_settings_profile_is_test():
    from django.conf import settings

    assert settings.BIM_ENV == "test"
    assert settings.DEBUG is False
