"""What the ledger does, one rule at a time."""

import psycopg
import pytest

from tests.support import Ledger


def test_a_transfer_moves_money(ledger):
    ledger.open(alice=1000, bob=0)
    ledger.run("transfer", source="alice", target="bob", amount=300)
    assert (ledger.balance("alice"), ledger.balance("bob"), ledger.balance("bank")) == (700, 300, -1000)


def test_a_fee_is_a_third_line(ledger):
    ledger.open(alice=1000, shop=0)
    made = ledger.run("transfer", source="alice", target="shop", amount=1000, fee=30, fee_account="fees")
    lines = ledger.db.execute("select account_id, amount from ledger.entries where transfer_id = %s", (made["id"],))
    assert dict(lines.fetchall()) == {"alice": -1000, "shop": 970, "fees": 30}


@pytest.mark.parametrize("body, code", [
    ({"amount": 1001}, "insufficient_funds"),
    ({"target": "nobody"}, "no_such_account"),
    ({"target": "alice"}, "same_account"),
    ({"target": "yuki"}, "different_currencies"),
    ({"fee": 5}, "no_fee_account"),
    ({"fee": 5, "fee_account": "bob"}, "same_account"),
    ({"fee": 100, "fee_account": "fees"}, "fee_too_large"),
])
def test_refused_transfers_change_nothing(ledger, body, code):
    ledger.open(alice=1000, bob=0)
    ledger.run("open_account", id="yuki", currency="JPY")
    before = ledger.value("select count(*) from ledger.transfers")
    answer = ledger.run("transfer", **{"source": "alice", "target": "bob", "amount": 100, **body})
    assert answer["error"] == code
    assert ledger.balance("alice") == 1000 and ledger.value("select count(*) from ledger.transfers") == before


def test_the_same_key_pays_once(ledger):
    ledger.open(alice=1000, bob=0)
    answers = [ledger.run("transfer", key="order-4711", source="alice", target="bob", amount=300) for _ in range(5)]
    assert ledger.balance("bob") == 300 and all(answer == answers[0] for answer in answers)


def test_a_key_belongs_to_one_request(ledger):
    ledger.open(alice=1000, bob=0)
    ledger.run("transfer", key="order-4711", source="alice", target="bob", amount=300)
    other = ledger.run("transfer", key="order-4711", source="alice", target="bob", amount=301)
    assert other["error"] == "key_reused" and ledger.balance("bob") == 300


def test_a_refusal_is_final_for_its_key(ledger):
    # Otherwise somebody who was told "no" could still pay later, because an old copy of the request arrives.
    ledger.open(alice=0, bob=0)
    request = {"key": "order-4711", "source": "alice", "target": "bob", "amount": 300}
    assert ledger.run("transfer", **request)["error"] == "insufficient_funds"
    ledger.run("transfer", source="bank", target="alice", amount=1000)
    assert ledger.run("transfer", **request)["error"] == "insufficient_funds" and ledger.balance("bob") == 0


def test_refunds_never_exceed_the_payment(ledger):
    ledger.open(alice=1000, shop=0)
    paid = ledger.run("transfer", source="alice", target="shop", amount=1000)["id"]
    assert ledger.run("refund", transfer_id=paid, amount=400)["amount"] == 400
    assert ledger.run("refund", transfer_id=paid, amount=601)["error"] == "refund_too_large"
    assert ledger.run("refund", transfer_id=paid)["amount"] == 600          # without an amount: the rest
    assert ledger.run("refund", transfer_id=paid)["error"] == "refund_too_large"
    assert (ledger.balance("alice"), ledger.balance("shop")) == (1000, 0)


def test_a_refund_can_not_be_refunded(ledger):
    ledger.open(alice=1000, shop=0)
    paid = ledger.run("transfer", source="alice", target="shop", amount=1000)["id"]
    back = ledger.run("refund", transfer_id=paid)["id"]
    assert ledger.run("refund", transfer_id=back)["error"] == "no_such_payment"


def test_a_shop_without_money_can_not_refund(ledger):
    ledger.open(alice=1000, shop=0)
    paid = ledger.run("transfer", source="alice", target="shop", amount=1000)["id"]
    ledger.run("transfer", source="shop", target="bank", amount=1000)
    assert ledger.run("refund", transfer_id=paid)["error"] == "insufficient_funds"


def test_held_money_can_not_be_spent(ledger):
    ledger.open(alice=1000, hotel=0)
    held = ledger.run("hold", source="alice", target="hotel", amount=800)["id"]
    assert ledger.balance("alice") == 1000
    assert ledger.run("transfer", source="alice", target="hotel", amount=201)["error"] == "insufficient_funds"
    assert ledger.run("hold", source="alice", target="hotel", amount=201)["error"] == "insufficient_funds"
    assert ledger.run("capture", hold_id=held, amount=801)["error"] == "capture_too_large"
    assert ledger.run("capture", hold_id=held, amount=500)["status"] == "captured"
    assert ledger.run("capture", hold_id=held)["error"] == "hold_is_over"
    assert (ledger.balance("alice"), ledger.balance("hotel")) == (500, 500)
    assert "error" not in ledger.run("transfer", source="alice", target="hotel", amount=500)    # the rest is free again


def test_a_released_hold_is_over(ledger):
    ledger.open(alice=1000, hotel=0)
    held = ledger.run("hold", source="alice", target="hotel", amount=800)["id"]
    assert ledger.run("release", hold_id=held)["status"] == "released"
    assert ledger.run("release", hold_id=held)["error"] == "hold_is_over"
    assert ledger.value("select held from ledger.accounts where id = 'alice'") == 0


def test_holds_expire(ledger):
    ledger.open(alice=1000, hotel=0)
    held = ledger.run("hold", source="alice", target="hotel", amount=800, seconds=0)["id"]
    assert ledger.run("capture", hold_id=held)["error"] == "hold_is_over"       # even before the cleaner came
    assert ledger.value("select ledger.expire_holds()") == 1
    assert ledger.value("select held from ledger.accounts where id = 'alice'") == 0


@pytest.mark.parametrize("statement", [
    "update ledger.entries set amount = amount + 1",
    "delete from ledger.entries",
    "update ledger.transfers set amount = 1",
    "truncate ledger.entries",
    "insert into ledger.entries values (1, 'fees', 5, null)",                    # money from nowhere
    "insert into ledger.transfers (kind, source, target, amount, currency)"
    " values ('transfer', 'bank', 'alice', 5, 'EUR')",
    "update ledger.accounts set balance = -1 where id = 'alice'",
    "update ledger.accounts set held = 1001 where id = 'alice'",
])
def test_not_even_direct_sql_can_break_the_books(ledger, statement):
    ledger.open(alice=1000)
    with pytest.raises(psycopg.Error):
        ledger.db.execute(statement)


def test_the_proof_finds_a_wrong_balance(url):
    # A balance changed by hand is the one thing the rules can't see. The proof can.
    ledger = Ledger(url)
    ledger.open(alice=1000)
    ledger.db.execute("update ledger.accounts set balance = 1005 where id = 'alice'")
    assert ledger.problems() == [("the balance differs from the lines", "alice", 1000, 1005)]
    ledger.db.close()
