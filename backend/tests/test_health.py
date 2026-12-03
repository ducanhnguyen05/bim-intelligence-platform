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


@pytest.mark.django_db
def test_health_reports_an_unreachable_database(monkeypatch):
    from django.db import OperationalError, connection

    def broken():
        raise OperationalError("connection refused")

    monkeypatch.setattr(connection, "cursor", broken)
    r = Client().get("/api/health")
    assert r.status_code == 503
    assert r.json() == {"status": "unavailable", "database": "unreachable"}


def _wsgi_get(path: str) -> int:
    """A request through Django's WSGI handler, as gunicorn makes it (the test Client skips connection upkeep)."""
    import io
    import sys

    from django.core.handlers.wsgi import WSGIHandler

    environ = {
        "REQUEST_METHOD": "GET",
        "PATH_INFO": path,
        "QUERY_STRING": "",
        "SERVER_NAME": "testserver",
        "SERVER_PORT": "80",
        "HTTP_HOST": "testserver",
        "wsgi.url_scheme": "http",
        "wsgi.input": io.BytesIO(b""),
        "wsgi.errors": sys.stderr,
    }
    status = []
    response = WSGIHandler()(environ, lambda s, headers, exc_info=None: status.append(s))
    b"".join(response)
    response.close()
    return int(status[0].split()[0])


@pytest.mark.django_db(transaction=True)
def test_requests_succeed_after_the_database_drops_kept_connections():
    """After a database restart, the API's kept-open connections are dead. The next request must still work:
    Django checks a reused connection first and reconnects (CONN_HEALTH_CHECKS), instead of failing once per
    gunicorn thread that held a connection."""
    from django.db import connection, connections

    assert _wsgi_get("/api/health") == 200  # opens the connection that is kept for reuse (CONN_MAX_AGE)
    pid = connection.connection.info.backend_pid
    admin = connections.create_connection("default")
    try:
        with admin.cursor() as c:  # what a PostgreSQL restart does to every client connection
            c.execute("SELECT pg_terminate_backend(%s)", [pid])
    finally:
        admin.close()
    assert _wsgi_get("/api/health") == 200
