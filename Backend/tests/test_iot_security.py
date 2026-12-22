"""Security tests for the IoT webhooks and MAC/IP exposure (issue #12).

The IoT router is mounted on a bare FastAPI app with a stubbed DB session,
so these tests need neither PostgreSQL nor Redis.
"""
import os
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import auth  # noqa: E402
from data.database import get_db  # noqa: E402
from routers import iot  # noqa: E402
from security.redaction import public_objet  # noqa: E402

TOKEN = "test-iot-token"
MAC = "aa:bb:cc:dd:ee:ff"


def _db_returning(objet):
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = objet
    return db


@pytest.fixture
def make_client(monkeypatch):
    def _make(objet=None, token=TOKEN):
        if token is None:
            monkeypatch.delenv("IOT_DEVICE_TOKEN", raising=False)
        else:
            monkeypatch.setenv("IOT_DEVICE_TOKEN", token)
        db = _db_returning(objet)
        app = FastAPI()
        app.include_router(iot.router)
        app.dependency_overrides[get_db] = lambda: db
        return TestClient(app), db
    return _make


HEARTBEAT = ("/iot/heartbeat", {"mac_adresse": MAC, "statut": "OK"})
STATUS = ("/iot/status", {"mac_adresse": MAC, "statut": "Panne"})


@pytest.mark.parametrize("path,body", [HEARTBEAT, STATUS])
class TestIotWebhookAuth:
    def test_missing_token_rejected(self, make_client, path, body):
        client, db = make_client()
        r = client.post(path, json=body)
        assert r.status_code == 401
        db.query.assert_not_called()

    def test_wrong_token_rejected(self, make_client, path, body):
        client, db = make_client()
        r = client.post(path, json=body, headers={"X-Device-Token": "wrong"})
        assert r.status_code == 401
        db.query.assert_not_called()

    def test_rejected_when_server_token_unset(self, make_client, path, body):
        # Fail closed: an unset IOT_DEVICE_TOKEN must not mean "no auth",
        # even when the caller sends an empty header.
        client, db = make_client(token=None)
        r = client.post(path, json=body, headers={"X-Device-Token": ""})
        assert r.status_code == 401
        db.query.assert_not_called()

    def test_valid_token_reaches_handler(self, make_client, path, body):
        # Unknown MAC -> 404 from the handler proves authentication passed.
        client, db = make_client(objet=None)
        r = client.post(path, json=body, headers={"X-Device-Token": TOKEN})
        assert r.status_code == 404
        db.query.assert_called()

    def test_no_mac_enumeration(self, make_client, path, body):
        # Without a valid token, known and unknown MACs get the same answer.
        known = SimpleNamespace(id_objet=1, mac_adresse=MAC, statut="Disponible")
        client_known, _ = make_client(objet=known)
        client_unknown, _ = make_client(objet=None)
        a = client_known.post(path, json=body, headers={"X-Device-Token": "wrong"})
        b = client_unknown.post(path, json=body, headers={"X-Device-Token": "wrong"})
        assert a.status_code == b.status_code == 401
        assert a.json() == b.json()


class TestThingDescription:
    def test_td_does_not_expose_mac(self, make_client):
        objet = SimpleNamespace(
            id_objet=7, mac_adresse=MAC, ip_adress="192.168.1.50",
            nom_marque="HP", nom_model="LaserJet", type_objet="Imprimante",
            description=None, fonctionnalites=[],
        )
        client, _ = make_client(objet=objet)
        r = client.get("/objets/7/td")
        assert r.status_code == 200
        assert r.json()["id"] == "urn:dev:id:7"
        assert MAC not in r.text
        assert "192.168.1.50" not in r.text


class TestRedaction:
    def test_public_objet_hides_mac_and_ip(self):
        row = {
            "id_objet": 3, "nom_model": "M404", "nom_marque": "HP",
            "type_objet": "Imprimante", "statut": "Disponible",
            "mac_adresse": MAC, "ip_adress": "192.168.1.50",
            "id_salle": 1, "pos_x": None, "pos_y": None, "url_photo": None,
        }
        out = public_objet(row)
        assert out.mac_adresse is None
        assert out.ip_adress is None
        assert out.id_objet == 3 and out.nom_model == "M404"

    def test_is_admin(self):
        assert auth.is_admin(SimpleNamespace(email=auth.ADMIN_EMAIL, id_utilisateur=0))
        assert not auth.is_admin(SimpleNamespace(email="user@example.com", id_utilisateur=5))
        assert not auth.is_admin(None)
