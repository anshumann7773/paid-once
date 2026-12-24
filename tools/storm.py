"""Pay with many clients at once while servers are killed and connections are cut. Then count the money.

    python -m tools.storm                         # the ledger
    python -m tools.storm --everything            # the ledger, also with refunds and holds
    python -m tools.storm --system transaction    # an ordinary server, for comparison
"""

import argparse
import asyncio
import json
import os
import random
import signal
import socket
import sys
import time
import uuid

import httpx
import psycopg

from ledger import db

CUSTOMERS, START = 20, 100_000                     # each customer begins with 1,000 euros
SERVERS, CLIENTS = 3, 40
APPS = {"ledger": "ledger.api:app", "steps": "tools.simple:app", "transaction": "tools.simple:app"}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Servers:
    def __init__(self, system: str, url: str):
        self.system, self.url, self.kills = system, url, 0
        self.ports = [free_port() for _ in range(SERVERS)]
        self.processes = [None] * SERVERS

    async def start(self, n: int) -> None:
        self.processes[n] = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "uvicorn", APPS[self.system], "--port", str(self.ports[n]), "--log-level", "critical",
            env={**os.environ, "DATABASE_URL": self.url, "SIMPLE": self.system},
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)

    async def kill(self, n: int) -> None:
        if self.processes[n].returncode is None:
            self.processes[n].send_signal(signal.SIGKILL)
            await self.processes[n].wait()

    async def ready(self) -> None:
        async with httpx.AsyncClient() as http:
            for port in self.ports:
                for _ in range(200):
                    try:
                        if (await http.get(f"http://127.0.0.1:{port}/health")).status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    await asyncio.sleep(0.1)
                else:
                    raise RuntimeError("a server did not start")


async def villain(servers: Servers, server: str, name: str, choose: random.Random, counts: dict) -> None:
    """Kill a random server every second, and cut half of the database connections every third time."""
    async with await psycopg.AsyncConnection.connect(server, autocommit=True) as admin:
        while True:
            await asyncio.sleep(1)
            n = choose.randrange(SERVERS)
            await servers.kill(n)
            counts["servers killed"] += 1
            await servers.start(n)
            if counts["servers killed"] % 3 == 0:
                cursor = await admin.execute("select count(pg_terminate_backend(pid)) from pg_stat_activity"
                                             " where datname = %s and random() < 0.5", (name,))
                counts["connections cut"] += (await cursor.fetchone())[0]


async def client(servers: Servers, http: httpx.AsyncClient, choose: random.Random, until: float, results: dict,
                 counts: dict, everything: bool) -> None:
    """Make payments one after the other. Without an answer, ask again with the same key, as every client has to."""
    async def ask(path: str, body: dict) -> dict | None:
        """The answer of the server if it said yes, or None."""
        key = body["reference"] if "reference" in body else new_key()
        while key not in results:
            port = choose.choice(servers.ports)
            # One client in twenty is impatient, and hangs up before the answer comes.
            patience = 0.02 if choose.random() < 0.05 else 5
            try:
                answer = await http.post(f"http://127.0.0.1:{port}{path}", json=body, timeout=patience,
                                         headers={"Idempotency-Key": key})
                if answer.status_code in (201, 422) and choose.random() < 0.02:
                    counts["answers lost on the way"] += 1
                elif answer.status_code in (201, 422):
                    results[key] = answer.json() if answer.status_code == 201 else None
                    continue
            except httpx.HTTPError:
                pass
            counts["requests sent again"] += 1
            await asyncio.sleep(0.05)
        return results[key]

    def new_key() -> str:
        return f"pay-{choose.getrandbits(64):016x}"

    customers = [f"customer-{n}" for n in range(CUSTOMERS)]
    while time.monotonic() < until:
        source, target = choose.sample(customers, 2)
        body, kind = {"source": source, "target": target, "amount": choose.randint(1, 60_000)}, choose.random()
        if not everything or kind < 0.4:
            await ask("/transfers", {**body, "reference": new_key()})
        elif kind < 0.7:
            paid = await ask("/transfers", {**body, "reference": new_key()})
            for _ in range(choose.randint(1, 3) if paid else 0):
                await ask(f"/transfers/{paid['id']}/refunds",
                          {"amount": choose.randint(1, body["amount"]), "reference": new_key()})
        elif held := await ask("/holds", body):
            if choose.random() < 0.3:
                await ask(f"/holds/{held['id']}/release", {})
            else:
                await ask(f"/holds/{held['id']}/capture",
                          {"amount": choose.randint(1, body["amount"]), "reference": new_key()})


def prepare(system: str, url: str) -> None:
    names = [f"customer-{n}" for n in range(CUSTOMERS)]
    if system == "ledger":
        db.create(url)
        with psycopg.connect(url) as ledger:
            db.run(ledger, "open-bank", "open_account", {"id": "bank", "currency": "EUR", "guarded": False})
            for name in names:
                db.run(ledger, f"open-{name}", "open_account", {"id": name, "currency": "EUR"})
                db.run(ledger, f"start-{name}", "transfer", {"source": "bank", "target": name, "amount": START})
        return
    from tools.simple import SCHEMA
    with psycopg.connect(url) as simple:
        simple.execute(SCHEMA)
        for name in names:
            simple.execute("insert into accounts values (%s, %s)", (name, START))


def told(results: dict) -> dict[str, int]:
    """What every customer must have, if the clients believe only the answers that they got."""
    money = {f"customer-{n}": START for n in range(CUSTOMERS)}
    moves = {answer["id"]: answer for answer in results.values() if answer and answer.get("kind")}
    for answer in results.values():
        if answer and answer.get("status") == "captured":
            # The answer names the transfer. The amount is in the books, so compare_balances() has added it.
            moves[answer["transfer_id"]] = answer["transfer"]
    for move in moves.values():
        money[move["source"]] -= move["amount"]
        money[move["target"]] += move["amount"]
    return money


def compare_balances(database: psycopg.Connection, results: dict) -> int:
    """How many customers have a different balance than their clients were told?"""
    for answer in results.values():
        if answer and answer.get("status") == "captured":
            row = database.execute("select source, target, amount from ledger.transfers where id = %s",
                                   (answer["transfer_id"],)).fetchone()
            answer["transfer"] = dict(zip(("source", "target", "amount"), row, strict=True))
    balances = dict(database.execute("select id, balance from ledger.accounts where guarded").fetchall())
    return sum(balances[name] != amount for name, amount in told(results).items())


def count(system: str, url: str, results: dict) -> dict:
    """Compare what the clients were told with what is in the database."""
    where = "ledger.transfers where source <> 'bank'" if system == "ledger" else "payments"
    accounts = "ledger.accounts where guarded" if system == "ledger" else "accounts"
    with psycopg.connect(url) as database:
        times = dict(database.execute(f"select reference, count(*) from {where} group by 1").fetchall())
        total, below = database.execute(f"select sum(balance)::bigint, count(*) filter (where balance < 0)"
                                        f" from {accounts}").fetchone()
        found = {
            "payments answered": len(results),
            "accepted": sum(answer is not None for answer in results.values()),
            "paid more than once": sum(n > 1 for n in times.values()),
            "accepted but not in the books": sum(
                yes is not None and (yes.get("kind") or system != "ledger") and key not in times
                for key, yes in results.items()),
            "refused but paid": sum(yes is None and key in times for key, yes in results.items()),
            "cents created or lost": total - CUSTOMERS * START,
            "accounts below zero": below,
        }
        if system == "ledger":
            found["balances that differ from the answers"] = compare_balances(database, results)
            found["holds still open"] = database.execute(
                "select count(*) from ledger.holds where status = 'open'").fetchone()[0]
            found["problems found by the proof"] = len(database.execute("select * from ledger.problems()").fetchall())
    return found


MUST_BE_ZERO = ["paid more than once", "accepted but not in the books", "refused but paid", "cents created or lost",
                "accounts below zero", "balances that differ from the answers", "holds still open",
                "problems found by the proof"]


async def storm(system: str, seconds: float, seed: int, everything: bool = False, server: str = db.DATABASE) -> dict:
    name, choose = f"storm_{uuid.uuid4().hex[:8]}", random.Random(seed)
    url = psycopg.conninfo.make_conninfo(server, dbname=name)
    with psycopg.connect(server, autocommit=True) as admin:
        admin.execute(f"create database {name}")
    servers, results = Servers(system, url), {}
    counts = {"servers killed": 0, "connections cut": 0, "answers lost on the way": 0, "requests sent again": 0}
    try:
        prepare(system, url)
        await asyncio.gather(*map(servers.start, range(SERVERS)))
        await servers.ready()
        async with httpx.AsyncClient(limits=httpx.Limits(max_connections=200)) as http:
            trouble = asyncio.create_task(villain(servers, server, name, random.Random(seed), counts))
            until = time.monotonic() + seconds
            await asyncio.gather(*(client(servers, http, random.Random(choose.random()), until, results, counts,
                                          everything)
                                   for _ in range(CLIENTS)))
            trouble.cancel()
            await asyncio.gather(trouble, return_exceptions=True)
        await asyncio.gather(*map(servers.kill, range(SERVERS)))
        return {"system": system, "seconds": seconds, **counts, **count(system, url, results)}
    finally:
        await asyncio.gather(*(servers.kill(n) for n in range(SERVERS) if servers.processes[n]))
        with psycopg.connect(server, autocommit=True) as admin:
            admin.execute(f"drop database {name} with (force)")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--system", choices=APPS, default="ledger")
    parser.add_argument("--seconds", type=float, default=20)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--everything", action="store_true", help="refunds and holds too, only for the ledger")
    parser.add_argument("--json", action="store_true")
    options = parser.parse_args()
    if options.everything and options.system != "ledger":
        parser.error("only the ledger knows refunds and holds")
    result = asyncio.run(storm(options.system, options.seconds, options.seed, options.everything))
    if options.json:
        print(json.dumps(result))
    else:
        for name, value in result.items():
            print(f"{name:40}{value:>12,}" if isinstance(value, int) else f"{name:40}{value:>12}")
    if options.system == "ledger" and any(result[name] for name in MUST_BE_ZERO):
        sys.exit("The books are wrong.")


if __name__ == "__main__":
    main()
