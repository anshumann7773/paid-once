# Why it is built like this

## The rules live in the database

A rule in the web server only holds for programs that go through this web server. A script, a second service or a person
with `psql` can forget it. In Postgres the rule holds for everybody. It is also faster, because a payment is one call
instead of six, and the locks are held for a shorter time.

The price: PL/pgSQL is less comfortable than Python, and fewer people know it. For about 300 lines that rarely change and
have to be right, that is a good trade.

## Whole cents

`0.1 + 0.2` is not `0.3` for a computer. Amounts are `bigint`, and the API refuses `10.0` as well as `"10"`, so nobody can
send euros by accident and have them read as cents without noticing the type.

## The key is saved together with the money

There are two tempting mistakes. If the key is saved *before* the payment, a crash in between leaves a key without a
payment, and the customer never pays. If it is saved *after* it, the same crash leaves a payment without a key, and the
customer pays twice. One transaction for both has no "in between".

If two copies of a request arrive at the same moment, the second `insert` of the key waits until the first transaction is
over. If that one succeeded, the copy returns its answer. If its server died, Postgres took everything back, and the copy
does the work.

## A refusal is final

"Not enough money" is saved as the answer for this key, like a success. Suppose it weren't. A shop is told "refused" and
sends the customer away. Later an old copy of the request arrives, there is money now, and the customer pays for nothing.
To try again, a client uses a new key.

## Locks, always in the same order

If one payment locks Alice and then Ben while another locks Ben and then Alice, both wait forever. Postgres notices it and
ends one of them. `lock_accounts` sorts the accounts first, so this can't happen between two transfers.

It uses `for no key update` and not `for update`. New rows in `transfers` point at the accounts, and Postgres takes a small
lock for each such reference. `for update` would make those wait for no reason.

A stricter isolation level (`serializable`) would also be right. Then every client has to repeat transactions that Postgres
gives up, and busy accounts cause many of those.

## Guarded and open accounts

A customer can't have less than nothing, so a payment has to look at the balance and hold the lock until it is finished.
Payments from the same customer therefore happen one after the other.

Our account at the bank and our income from fees have no such limit. Nothing has to be checked, so nothing is locked or
updated. Each payment only adds a line, and the balance is added up when somebody asks. The benchmark shows the difference:
with 16 clients, 15,287 payments per second instead of 4,212.

The price is a slower read. With many millions of lines, one would save the sum of each finished day.

## Lines are zero together

This is checked by a *deferred* trigger, at the end of the transaction, because after the first of two lines the sum can't
be zero yet. It also catches a transfer without any lines.

## What the proof can and can't see

`ledger.problems()` doesn't trust the triggers. It calculates everything again from the lines: every transfer is zero,
every currency is zero, stored balances equal the sum of their lines, held money equals the open holds, and no payment was
refunded too much.

It can't see a forgery that changes lines and balances so that they fit together. For that, compare the books with
somebody who keeps their own: `ledger/reconcile.py` does it with the statement of a bank.
