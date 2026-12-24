"""Every test gets an empty ledger in a real Postgres. Set DATABASE_URL to choose the server."""

import uuid

import psycopg
import pytest

from ledger import db
from tests.support import SERVER, Ledger, address


@pytest.fixture(scope="session")
def template():
    name = f"ledger_template_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(SERVER, autocommit=True) as server:
        server.execute(f"create database {name}")
        db.create(address(name))
        yield name
        server.execute(f"drop database {name}")


@pytest.fixture
def url(template):
    name = f"ledger_test_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(SERVER, autocommit=True) as server:
        server.execute(f"create database {name} template {template}")
        yield address(name)
        server.execute(f"drop database {name} with (force)")


@pytest.fixture
def ledger(url):
    made = Ledger(url)
    yield made
    try:
        assert made.problems() == []        # whatever a test does, the books stay right
    finally:
        made.db.close()
