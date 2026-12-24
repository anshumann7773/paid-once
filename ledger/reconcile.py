"""Compare our books with the statement of the bank, line by line.

    python -m ledger.reconcile statement.csv --account bank

The statement needs the columns reference and amount (in cents, positive if we received it). Our account "bank" shows
the same payments from the other side, so its amounts have the opposite sign.
"""

import argparse
import csv
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass

import psycopg

from ledger import db


@dataclass(frozen=True, order=True)
class Difference:
    kind: str
    reference: str
    ours: int
    theirs: int


def compare(ours: list[tuple[str | None, int]], theirs: list[tuple[str | None, int]]) -> list[Difference]:
    """Both sides are (reference, amount). Several lines can share a reference, for example a payment and its refund."""
    books, bank = defaultdict(Counter), defaultdict(Counter)
    for side, lines in ((books, ours), (bank, theirs)):
        for reference, amount in lines:
            side[reference or ""][amount] += 1
    found = []
    for reference in books.keys() | bank.keys():
        # Equal amounts cancel out. What is left has no partner on the other side.
        we = sorted((books[reference] - bank[reference]).elements())
        they = sorted((bank[reference] - books[reference]).elements())
        if reference:
            while we and they and (we[0] > 0) == (they[0] > 0):
                found.append(Difference("different amount", reference, we.pop(0), they.pop(0)))
        known = books[reference]
        found += [Difference("missing at the bank", reference, amount, 0) for amount in we]
        found += [Difference("twice at the bank" if reference and known[amount] else "missing in our books",
                             reference, 0, amount) for amount in they]
    return sorted(found)


def our_lines(url: str, account: str) -> list[tuple[str | None, int]]:
    with psycopg.connect(url) as ledger:
        return ledger.execute("select t.reference, -e.amount from ledger.entries e"
                              " join ledger.transfers t on t.id = e.transfer_id where e.account_id = %s",
                              (account,)).fetchall()


def read(path: str) -> list[tuple[str | None, int]]:
    with open(path, newline="", encoding="utf-8-sig") as file:
        return [(line["reference"].strip(), int(line["amount"])) for line in csv.DictReader(file)]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("statement")
    parser.add_argument("--account", default="bank")
    options = parser.parse_args()
    differences = compare(our_lines(db.DATABASE, options.account), read(options.statement))
    for d in differences:
        print(f"{d.kind:22} {d.reference or '(no reference)':30} ours {d.ours / 100:>12,.2f}"
              f"   bank {d.theirs / 100:>12,.2f}")
    if differences:
        sys.exit(f"{len(differences)} differences")
    print("Every line has its partner.")


if __name__ == "__main__":
    main()
