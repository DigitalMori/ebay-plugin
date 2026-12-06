"""The plugin through the real application: routes exist and are staff-only."""

from tests.conftest import client, customer_headers, db_session, registered_customer, setup_test_db  # noqa: F401


def test_routes_require_staff(client, customer_headers):
    assert client.get("/api/v1/plugins/ebay/status").status_code in (401, 403)
    assert client.post("/api/v1/plugins/ebay/import").status_code in (401, 403)
    assert client.get("/api/v1/plugins/ebay/status", headers=customer_headers).status_code == 403
    assert client.post("/api/v1/plugins/ebay/import", headers=customer_headers).status_code == 403
