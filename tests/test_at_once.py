"""Many programs at the same time."""

import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest

from ledger import db


def at_once(url: str, jobs: list) -> list[dict]:
    """Start all jobs at the same moment, each with a connection of its own."""
    ready = threading.Barrier(len(jobs))

    def work(job):
        key, action, body = job
        with psycopg.connect(url, autocommit=True) as connection:
            ready.wait()
            return db.run(connection, key, action, body)[0]
    with ThreadPoolExecutor(len(jobs)) as pool:
        return list(pool.map(work, jobs))


def test_the_same_request_20_times_at_once(ledger):
    ledger.open(alice=1000, bob=0)
    job = ("order-4711", "transfer", {"source": "alice", "target": "bob", "amount": 300})
    answers = at_once(ledger.url, [job] * 20)
    assert ledger.balance("bob") == 300 and all(answer == answers[0] for answer in answers)


def test_the_last_money_is_spent_once(ledger):
    ledger.open(alice=1000, bob=0)
    answers = at_once(ledger.url, [(f"order-{n:04}", "transfer", {"source": "alice", "target": "bob", "amount": 300})
                                   for n in range(20)])
    assert sum("error" not in answer for answer in answers) == 3 and ledger.balance("alice") == 100


def test_refunds_at_once(ledger):
    ledger.open(alice=1000, shop=5000)
    paid = ledger.run("transfer", source="alice", target="shop", amount=1000)["id"]
    at_once(ledger.url, [(f"refund-{n:04}", "refund", {"transfer_id": paid, "amount": 300}) for n in range(20)])
    assert ledger.balance("alice") == 900


def test_a_hold_ends_once(ledger):
    ledger.open(alice=1000, hotel=0)
    held = ledger.run("hold", source="alice", target="hotel", amount=800)["id"]
    answers = at_once(ledger.url, [(f"end-{n:06}", "capture" if n % 2 else "release", {"hold_id": held})
                                   for n in range(20)])
    assert sum("error" not in answer for answer in answers) == 1


def test_payments_in_all_directions_do_not_block_each_other(ledger):
    # Without a fixed order of locks, Postgres would have to end some of these ("deadlock detected").
    names = ["ann", "ben", "cem", "dia"]
    ledger.open(**dict.fromkeys(names, 100_000))

    def work(seed):
        choose = random.Random(seed)
        with psycopg.connect(ledger.url, autocommit=True) as connection:
            for n in range(60):
                source, target = choose.sample(names, 2)
                db.run(connection, f"worker-{seed}-{n}", "transfer",
                       {"source": source, "target": target, "amount": choose.randint(1, 500)})
    with ThreadPoolExecutor(12) as pool:
        list(pool.map(work, range(12)))
    assert sum(map(ledger.balance, names)) == 400_000
    assert ledger.value("select count(*) from ledger.transfers") == 4 + 12 * 60


@pytest.mark.parametrize("commits", [True, False])
def test_a_second_copy_waits_for_the_first(ledger, commits):
    """The first server dies, or finishes, while the copy is waiting."""
    ledger.open(alice=1000, bob=0)
    job = ("order-4711", "transfer", {"source": "alice", "target": "bob", "amount": 300})
    first = psycopg.connect(ledger.url)
    db.run(first, *job)
    with ThreadPoolExecutor(1) as pool, psycopg.connect(ledger.url, autocommit=True) as second:
        copy = pool.submit(db.run, second, *job)
        time.sleep(0.3)
        assert not copy.done()
        if commits:
            first.commit()
        first.close()
        answer, repeated = copy.result(timeout=5)
    assert repeated is commits and "error" not in answer and ledger.balance("bob") == 300
