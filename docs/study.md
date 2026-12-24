# Study guide

Read this in order, with the code open next to it. It takes an evening. At the end there are questions that you should be
able to answer without looking.

## 1. See the problem first

Open the page (`cd web && npm install && npm run dev`) and press each button once. Say in your own words what went wrong on
the left side. There are only three different mistakes:

| Mistake | Button | What helps |
|---|---|---|
| The same payment is done twice | Lose the answer | a key for each payment |
| Half of a payment is saved | Kill the server halfway | a transaction |
| Two payments use the same old balance | Two payments at once | a lock |

Everything else in this project is detail around these three.

## 2. Double entry

Merchants have done this for more than 500 years. You never write "Alice has 700 now". You write where money came from and
where it went:

| Transfer | Account | Amount |
|---|---|---:|
| 7 | alice | −1000 |
| 7 | shop | +970 |
| 7 | fees | +30 |

The lines of a transfer are always zero together, so the whole ledger is always zero. If it isn't, something is wrong, and
you know it immediately. Money from outside comes from the account `bank`, which goes below zero: that is what the bank
holds for us.

**Do this:** open `ledger/schema.sql`, find the tables `transfers` and `entries`, and find the trigger that checks the zero.

## 3. Follow one payment

`POST /transfers` with a key goes this way:

1. `ledger/api.py`, `transfer`: is the request well formed? Whole cents, known fields, a key?
2. `ledger.run` in `schema.sql`: write down the key. If it is there already, return the old answer and stop.
3. `ledger.transfer` → `lock_accounts`: lock both customers, in alphabetical order.
4. `ledger.post`: is there enough money? Then write the transfer, its lines and the new balances.
5. Back in `run`: save the answer next to the key.
6. The transaction ends. The trigger checks the zero. Only now can others see any of it.

**Do this:** at each step, ask "what if the server dies here?" The answer is always the same, and that is the point.

## 4. Break it

Change something, run `pytest`, and see which test notices:

- Remove `for no key update` in `lock_accounts`. (`test_at_once.py`)
- Remove `order by id` in the same line, and run the tests a few times. Why don't they always fail?
- In `run`, return the refusal without saving it. (`test_a_refusal_is_final_for_its_key`)

## 5. Words you will hear

- **Idempotent:** doing it twice has the same effect as doing it once.
- **Atomic:** all of it happens, or nothing.
- **Race condition:** the result depends on who is faster.
- **Lost update:** two programs read the same old value, and the second write wipes out the first.
- **Deadlock:** two programs wait for each other forever.
- **Authorise and capture:** first hold the money, take it later. Hotels and petrol stations do it.
- **Reconciliation:** comparing your books with somebody else's.

## 6. Questions people ask

**Why isn't a transaction enough?**
At the normal level, *read committed*, two transactions can read the same balance before either of them writes. A
transaction gives you "all or nothing", but not "one after the other". You need a lock or a stricter level for that.

**Why does the client choose the key, and not the server?**
Because the problem is a lost answer. If the server chose the key, the client would lose the key along with the answer.

**What if the same key comes with a different amount?**
Then the client has a bug. The server refuses it (`409`, `key_reused`) and doesn't guess.

**Can you promise that a request arrives exactly once?**
No, nobody can do that over a network. The client sends it *at least* once, and the server makes repeating harmless.
Together this has the effect of exactly once.

**What is the bottleneck?**
One account that everybody pays, because the payments wait for its lock. Accounts without a limit don't need the lock.
See the table in the README.

**How do you know that it works?**
Tests for each rule, invented stories that are compared with a simple model, and the storm: real servers killed with
`kill -9` while 40 clients pay. The same storm finds mistakes in the two ordinary servers, so it is able to find them.

**Your proof says that the books are right. Is that enough?**
No. If a customer is charged twice and both payments are booked cleanly, the books are perfect and the customer is still angry. The
proof can't know what was *meant*. That is why the storm also compares the balances with the answers that the clients got.

**What would you do next?**
Logins and keys per client, saved daily balances for open accounts, and exchanging currencies.
