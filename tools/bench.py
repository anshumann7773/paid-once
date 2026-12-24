"""How many payments per second? Everybody pays the same shop, which is the hardest case.

    python -m tools.bench
"""

import argparse
import json
import multiprocessing
import random
import time
import uuid

import psycopg

from ledger import db

CUSTOMERS = 1000


def work(url: str, target: str, seconds: float, seed: str, answers) -> None:
    choose, times = random.Random(f"{url} {target} {seconds} {seed}"), []
    with psycopg.connect(url, autocommit=True) as connection:
        until = time.perf_counter() + seconds
        while (begin := time.perf_counter()) < until:
            other = target or f"customer-{choose.randrange(CUSTOMERS, 2 * CUSTOMERS)}"
            answer, _ = db.run(connection, f"bench-{choose.getrandbits(80):020x}", "transfer",
                               {"source": f"customer-{choose.randrange(CUSTOMERS)}", "target": other, "amount": 1})
            assert "error" not in answer, answer
            times.append(time.perf_counter() - begin)
    answers.put(times)


def measure(url: str, target: str, clients: int, seconds: float) -> dict:
    answers = multiprocessing.Queue()
    workers = [multiprocessing.Process(target=work, args=(url, target, seconds, f"{clients}-{n}", answers))
               for n in range(clients)]
    for worker in workers:
        worker.start()
    times = sorted(t for _ in workers for t in answers.get(timeout=seconds + 60))
    for worker in workers:
        worker.join()
    return {"clients": clients, "per second": round(len(times) / seconds),
            "median ms": round(times[len(times) // 2] * 1000, 2),
            "p99 ms": round(times[int(len(times) * 0.99)] * 1000, 2)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--seconds", type=float, default=5)
    parser.add_argument("--clients", type=int, nargs="+", default=[1, 8, 16])
    options = parser.parse_args()
    name = f"bench_{uuid.uuid4().hex[:8]}"
    url = psycopg.conninfo.make_conninfo(db.DATABASE, dbname=name)
    with psycopg.connect(db.DATABASE, autocommit=True) as admin:
        admin.execute(f"create database {name}")
        try:
            db.create(url)
            with psycopg.connect(url) as ledger:
                db.run(ledger, "open-bank", "open_account", {"id": "bank", "currency": "EUR", "guarded": False})
                for guarded, shop in ((True, "guarded-shop"), (False, "open-shop")):
                    db.run(ledger, f"open-{shop}", "open_account", {"id": shop, "currency": "EUR", "guarded": guarded})
                for n in range(2 * CUSTOMERS):
                    db.run(ledger, f"open-{n:06}", "open_account", {"id": f"customer-{n}", "currency": "EUR"})
                    db.run(ledger, f"start-{n:06}", "transfer",
                           {"source": "bank", "target": f"customer-{n}", "amount": 10**9})
            for title, target in (("many different receivers", ""), ("one guarded receiver", "guarded-shop"),
                                  ("one open receiver", "open-shop")):
                for clients in options.clients:
                    print(json.dumps({"case": title, **measure(url, target, clients, options.seconds)}), flush=True)
            with psycopg.connect(url) as ledger:
                begin = time.perf_counter()
                wrong = ledger.execute("select count(*) from ledger.problems()").fetchone()[0]
                transfers = ledger.execute("select count(*) from ledger.transfers").fetchone()[0]
            print(json.dumps({"case": "proof", "transfers": transfers, "problems": wrong,
                              "seconds": round(time.perf_counter() - begin, 2)}))
        finally:
            admin.execute(f"drop database {name} with (force)")


if __name__ == "__main__":
    main()
