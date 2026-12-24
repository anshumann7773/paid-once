# Paid Once

**A payments ledger that charges you once, even if the answer gets lost, the server is killed, or everybody pays at the
same moment.** Double-entry bookkeeping in Postgres, with a small FastAPI server in front of it.

Your phone sends a payment and the train enters a tunnel. Did it work? The phone can't know, so it sends the payment
again. A careless server charges you twice. This one recognises the request and repeats its first answer.

**[Try it in your browser](https://anshumann7773.github.io/paid-once/)**

[![Two payment servers after a crash: the ordinary one lost money, Paid Once did not](docs/page.jpg)](https://anshumann7773.github.io/paid-once/)

## Does it hold?

`tools/storm.py` lets 40 clients pay each other through three server processes. Every second it kills one of them with
`kill -9`, it keeps cutting database connections, and it loses 2 of 100 answers. Clients ask again until they know the
result. Then it compares what the clients were told with what is in the books. 15 seconds each, on a MacBook with an M2:

| | Step by step | In a transaction | **Paid Once** |
|---|---:|---:|---:|
| Servers killed | 14 | 14 | 14 |
| Payments answered | 5,590 | 6,123 | 6,083 |
| Paid more than once | 67 | 70 | **0** |
| Refused, but paid | 15 | 22 | **0** |
| Money created or lost | €3,102.12 | €4,399.72 | **€0.00** |

The first two are ordinary servers (`tools/simple.py`) that read a balance, check it and write the new one. The second one
does it inside a transaction, which is the usual advice. It isn't enough: at Postgres' normal isolation level two payments
can still read the same balance, and a payment that is sent again is simply a new payment.

**With refunds and holds too.** `--everything` mixes payments, partial refunds, holds, captures and releases:
6,045 answered requests while 14 servers were killed. Afterwards it rebuilds every balance only from the
answers that the clients got, and compares it with the books. All of them were equal. To see whether this test can fail, I
broke the ledger on purpose, so that it forgot the keys of refunds. The ledger's own proof found nothing, because every single
refund was booked correctly. The comparison with the clients found 19 wrong balances.

## How it works

Four ideas, all in one file, [`ledger/schema.sql`](ledger/schema.sql):

1. **Money only moves.** Every transfer writes two or three lines that are zero together. Postgres checks this when a
   transaction ends, and refuses to change or delete old lines.
2. **A key for each payment.** The client chooses it. The key, the money and the answer are saved in one transaction, so
   a repeated request finds either nothing or a finished answer. Never half of one.
3. **Locks in a fixed order.** Two payments that touch the same customer wait for each other, and they can't block each
   other forever.
4. **A proof.** `GET /proof` adds up the whole ledger again and lists everything that is wrong. An empty list means that
   the books are right.

It also has refunds (never more than was paid), holds like a hotel's deposit on your card, fees, and a tool that compares
the books with the statement of a bank.

The reasons behind these choices are in [docs/design.md](docs/design.md). To learn the project from the beginning, with
questions to test yourself, read [docs/study.md](docs/study.md).

## Try it

```bash
docker compose up --build
```

```bash
new() { curl -s localhost:8000/$1 -H "Idempotency-Key: $2" -H "Content-Type: application/json" -d "$3"; echo; }

new accounts  open-bank-1  '{"id": "bank", "currency": "EUR", "guarded": false}'
new accounts  open-alice-1 '{"id": "alice", "currency": "EUR"}'
new accounts  open-cafe-1  '{"id": "cafe", "currency": "EUR"}'
new transfers top-up-1     '{"source": "bank", "target": "alice", "amount": 5000}'
new transfers coffee-1     '{"source": "alice", "target": "cafe", "amount": 450}'
new transfers coffee-1     '{"source": "alice", "target": "cafe", "amount": 450}'   # the same payment again

curl localhost:8000/accounts/alice     # 4550: she paid once
curl localhost:8000/proof
```

All requests are described at `localhost:8000/docs`. Amounts are whole cents.

**In the browser:** `web/` is a page that runs the same `schema.sql` on a real Postgres inside your browser
([PGlite](https://pglite.dev)). Lose answers, kill the server, or write your own SQL to break the books.

```bash
cd web && npm install && npm run dev
```

## Speed

Calls to `ledger.run` directly in Postgres 16, everything on the same MacBook, 4 seconds each:

| Payments per second | 1 client | 8 clients | 16 clients |
|---|---:|---:|---:|
| Many different receivers | 3,940 | 13,474 | 15,893 |
| Everybody pays one *guarded* account | 4,612 | 4,480 | 4,212 |
| Everybody pays one *open* account | 4,842 | 15,965 | 15,287 |

One busy account is the classic bottleneck of a ledger, because every payment has to lock it. Accounts that may go below
zero don't need that lock, so here they aren't locked. Checking all 332,823 transfers afterwards took 1.0 second.

Take these as a comparison of the three cases, not as a promise. The web server, a network and a disk that confirms every
write make each payment slower.

## Tests

```bash
pip install -r requirements-dev.txt
export DATABASE_URL=postgresql://postgres@localhost:5432/postgres   # any Postgres you may create databases in
pytest
python -m tools.storm --everything
python -m tools.bench
```

The tests cover each rule, 20 identical requests at the same moment, and a server that dies while a copy of its request is
waiting. Hypothesis also invents hundreds of stories out of payments, refunds, holds and repeated requests, and compares
the ledger with a tiny model of it in Python. It found a bug on its first run: a fee as large as the payment crashed
instead of being refused.

## What it doesn't do

- **No login.** Whoever reaches the server can move money. It belongs behind a service that knows who is asking.
- **One currency per transfer.** Exchanging money would need two transfers and an account for the exchange.
- **The owner of the database can still cheat** by switching the rules off. The proof finds changed balances, but not a
  complete and consistent forgery.
- **Keys are kept forever**, and they are shared by all clients. A real service would keep them per client and delete old
  ones.
- It has never handled real money.

MIT licence

I built this project with the help of an AI coding assistant.
