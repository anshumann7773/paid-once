"""Helpers for the tests."""

import itertools
import os

import psycopg

from ledger import db

SERVER = os.environ.get("DATABASE_URL", "postgresql://postgres@localhost:5432/postgres")


def address(name: str) -> str:
    return psycopg.conninfo.make_conninfo(SERVER, dbname=name)


class Ledger:
    """Short commands for tests. Each one gets a new key if none is given."""

    def __init__(self, url: str):
        self.url, self.numbers = url, itertools.count()
        self.db = psycopg.connect(url, autocommit=True)

    def run(self, action: str, key: str | None = None, **body) -> dict:
        return db.run(self.db, key or f"test-key-{next(self.numbers)}", action, body)[0]

    def open(self, **balances: int) -> None:
        """Open the outside world and customers with some money."""
        self.run("open_account", id="bank", currency="EUR", guarded=False)
        self.run("open_account", id="fees", currency="EUR", guarded=False)
        for name, amount in balances.items():
            self.run("open_account", id=name, currency="EUR")
            if amount:
                self.run("transfer", source="bank", target=name, amount=amount)

    def balance(self, name: str) -> int:
        return self.db.execute("select ledger.balance(%s)", (name,)).fetchone()[0]

    def value(self, query: str, *values):
        return self.db.execute(query, values).fetchone()[0]

    def problems(self) -> list:
        return self.db.execute("select * from ledger.problems()").fetchall()
