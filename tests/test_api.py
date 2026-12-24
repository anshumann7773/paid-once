"""The web server: status codes, wrong requests, and a database that goes away."""

import psycopg
import pytest
from fastapi.testclient import TestClient

from ledger import api, db
from tests.support import SERVER


@pytest.fixture
def web(url, monkeypatch):
    monkeypatch.setattr(db, "DATABASE", url)
    with TestClient(api.app) as client:
        def post(path, key, **body):
            return client.post(path, json=body, headers={"Idempotency-Key": key})
        client.pay = post
        post("/accounts", "open-bank", id="bank", currency="EUR", guarded=False)
        post("/accounts", "open-alice", id="alice", currency="EUR")
        post("/transfers", "first-money", source="bank", target="alice", amount=1000)
        yield client


def test_paying_twice_pays_once(web):
    first, second = (web.pay("/transfers", "order-4711", source="alice", target="bank", amount=300) for _ in range(2))
    assert first.status_code == second.status_code == 201 and first.json() == second.json()
    assert "idempotent-replay" not in first.headers and second.headers["idempotent-replay"] == "true"
    assert web.get("/accounts/alice").json() == {
        "id": "alice", "currency": "EUR", "guarded": True, "balance": 700, "held": 0, "available": 700}


def test_status_codes(web):
    pay = {"source": "alice", "target": "bank"}
    assert web.pay("/transfers", "too-much", **pay, amount=5000).status_code == 422
    assert web.pay("/transfers", "nobody--", source="nobody", target="bank", amount=1).status_code == 404
    assert web.pay("/transfers", "first-money", **pay, amount=1).status_code == 409
    assert web.get("/accounts/nobody").status_code == 404
    assert web.post("/transfers", json={**pay, "amount": 1}).status_code == 422        # no key


@pytest.mark.parametrize("amount", [0, -5, 10.5, 10.0, "10", True, None, 10**30])
def test_strange_amounts(web, amount):
    assert web.pay("/transfers", "strange-", source="alice", target="bank", amount=amount).status_code == 422
    assert web.get("/accounts/alice").json()["balance"] == 1000


def test_misspelt_fields_are_not_ignored(web):
    assert web.pay("/transfers", "misspelt", source="alice", target="bank", amount=100, fees=5).status_code == 422


def test_hold_capture_refund(web):
    held = web.pay("/holds", "hold-0001", source="alice", target="bank", amount=800).json()
    done = web.pay(f"/holds/{held['id']}/capture", "capture-1", amount=500).json()
    assert web.pay(f"/transfers/{done['transfer_id']}/refunds", "refund-01", amount=200).status_code == 201
    lines = web.get("/accounts/alice/entries").json()
    assert [line["amount"] for line in lines] == [200, -500, 1000]
    older = web.get("/accounts/alice/entries", params={"before": lines[0]["transfer_id"], "limit": 1}).json()
    assert [line["amount"] for line in older] == [-500]
    assert web.get("/proof").json() == {"right": True, "transfers": 3, "problems": []}


def test_the_database_restarts(web, url):
    name = psycopg.conninfo.conninfo_to_dict(url)["dbname"]
    with psycopg.connect(SERVER, autocommit=True) as server:
        server.execute("select pg_terminate_backend(pid) from pg_stat_activity where datname = %s", (name,))
    assert web.pay("/transfers", "order-4711", source="alice", target="bank", amount=300).status_code == 201
