"""The connection to Postgres, and the one function that changes money."""

import os
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

DATABASE = os.environ.get("DATABASE_URL", "postgresql://postgres@localhost:5432/postgres")
SCHEMA = (Path(__file__).parent / "schema.sql").read_text()


def create(url: str = DATABASE) -> None:
    """Create the ledger if it is not there yet. Safe to run from several servers at once."""
    with psycopg.connect(url) as db:
        db.execute("select pg_advisory_xact_lock(7203)")
        if not db.execute("select to_regnamespace('ledger')").fetchone()[0]:
            db.execute(SCHEMA)


def run(db: psycopg.Connection, key: str, action: str, body: dict) -> tuple[dict, bool]:
    """Do something once. Returns the answer, and whether it is the repeated answer to an earlier request."""
    return db.execute("select answer, repeated from ledger.run(%s, %s, %s)", (key, action, Jsonb(body))).fetchone()
