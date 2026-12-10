import pytest
from fastapi.testclient import TestClient

from payrollpilot.api import app

api = TestClient(app)
LUMEN = {"id": "it-lumen", "name": "Lumen Design S.r.l.", "country": "IT"}
ANDES = {"id": "co-andes", "name": "Andes Alimentos S.A.S.", "country": "CO"}


@pytest.mark.parametrize("headers", [{}, {"X-User-Id": "mallory"}])
def test_missing_or_unknown_user_is_401(headers):
    assert api.get("/clients", headers=headers).status_code == 401


def test_user_lists_only_clients_they_may_access():
    assert api.get("/clients", headers={"X-User-Id": "bruno"}).json() == [ANDES]
    assert api.get("/clients", headers={"X-User-Id": "ana"}).json() == [ANDES, LUMEN]


@pytest.mark.parametrize("client_id", ["it-lumen", "does-not-exist"])
def test_no_access_and_unknown_client_are_both_403(client_id):
    assert api.get(f"/clients/{client_id}", headers={"X-User-Id": "bruno"}).status_code == 403


def test_user_with_access_reads_the_client():
    response = api.get("/clients/it-lumen", headers={"X-User-Id": "ana"})
    assert response.status_code == 200
    assert response.json() == LUMEN
