import pytest

from ledger.reconcile import compare, our_lines, read


@pytest.mark.parametrize("ours, theirs, kinds", [
    ([("a", 100), ("b", -50)], [("b", -50), ("a", 100)], []),
    ([("a", 100)], [], ["missing at the bank"]),
    ([], [("a", 100)], ["missing in our books"]),
    ([("a", 100)], [("a", 90)], ["different amount"]),
    ([("a", 100)], [("a", 100), ("a", 100)], ["twice at the bank"]),
    ([("a", 100), ("a", -100)], [("a", 100), ("a", -100)], []),                     # paid and refunded
    ([("a", 100), ("a", -100)], [("a", 100)], ["missing at the bank"]),             # the refund did not arrive
    ([("a", 100)], [("a", -100)], ["missing at the bank", "missing in our books"]),
    ([(None, 100)], [("", 100)], []),
    ([(None, 100)], [("", 90)], ["missing at the bank", "missing in our books"]),   # no reference, so no guessing
])
def test_differences(ours, theirs, kinds):
    assert [difference.kind for difference in compare(ours, theirs)] == kinds


def test_with_a_real_ledger(ledger, tmp_path):
    ledger.open(alice=0)
    ledger.run("transfer", source="bank", target="alice", amount=500, reference="topup-1")
    ledger.run("transfer", source="alice", target="bank", amount=200, reference="payout-1")
    statement = tmp_path / "statement.csv"
    statement.write_text("date,reference,amount\n2026-12-24,topup-1,500\n2026-12-24,payout-1,-200\n")
    assert compare(our_lines(ledger.url, "bank"), read(statement)) == []
