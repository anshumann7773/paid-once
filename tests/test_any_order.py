"""Hypothesis invents long stories and compares the ledger with a tiny model of it in Python."""

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

NAMES = ["ann", "ben", "cem"]
names, amounts, picks = st.sampled_from(NAMES), st.integers(1, 700), st.integers(0, 50)
steps = st.one_of(
    st.tuples(st.just("transfer"), names, names, amounts, st.integers(0, 20)),
    st.tuples(st.just("refund"), picks, st.none() | amounts),
    st.tuples(st.just("hold"), names, names, amounts),
    st.tuples(st.just("capture"), picks, st.none() | amounts),
    st.tuples(st.just("release"), picks),
    st.tuples(st.just("again"), picks))


class Model:
    """The same rules, written as simply as possible."""

    def __init__(self):
        self.money, self.held = dict.fromkeys(NAMES, 1000), dict.fromkeys(NAMES, 0)
        self.payments, self.holds = [], []

    def free(self, name):
        return self.money[name] - self.held[name]

    def move(self, source, target, amount, fee=0):
        self.money[source] -= amount
        self.money[target] += amount - fee

    def transfer(self, source, target, amount, fee):
        if source == target or fee >= amount or self.free(source) < amount:
            return False
        self.move(source, target, amount, fee)
        self.payments.append([source, target, amount])
        return True

    def refund(self, payment, amount):
        source, target, rest = payment
        amount = amount or rest
        if not rest or amount > rest or self.free(target) < amount:
            return False
        self.move(target, source, amount)
        payment[2] -= amount
        return True

    def hold(self, source, target, amount):
        if source == target or self.free(source) < amount:
            return False
        self.held[source] += amount
        self.holds.append([source, target, amount, True])
        return True

    def end(self, hold, amount):
        source, target, most, is_open = hold
        if not is_open or amount > most:
            return False
        hold[3] = False
        self.held[source] -= most
        if amount:
            self.move(source, target, amount)
            self.payments.append([source, target, amount])
        return True


@settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(story=st.lists(steps, max_size=25))
def test_every_story_ends_like_the_model(ledger, story):
    ledger.db.execute("begin")
    try:
        ledger.open(**dict.fromkeys(NAMES, 1000))
        model, payments, holds, sent = Model(), [], [], []
        for step in story:
            action, *rest = step
            if action == "again":                       # an old request arrives once more
                if sent:
                    key, name, body, answer = sent[rest[0] % len(sent)]
                    assert ledger.run(name, key=key, **body) == answer
                continue
            if action in ("transfer", "hold"):
                body = dict(zip(("source", "target", "amount", "fee"), rest, strict=False))
                if body.get("fee"):
                    body["fee_account"] = "fees"
                works = getattr(model, action)(*rest)
            elif action == "refund":
                if not payments:
                    continue
                at = rest[0] % len(payments)
                body = {"transfer_id": payments[at]} | ({"amount": rest[1]} if rest[1] else {})
                works = model.refund(model.payments[at], rest[1])
            else:
                if not holds:
                    continue
                at = rest[0] % len(holds)
                taken = 0 if action == "release" else rest[1] or model.holds[at][2]
                body = {"hold_id": holds[at]} | ({"amount": rest[1]} if action == "capture" and rest[1] else {})
                works = model.end(model.holds[at], taken)
            key = f"story-{len(sent):04}"
            answer = ledger.run(action, key=key, **body)
            sent.append((key, action, body, answer))
            assert ("error" not in answer) is works, (step, answer)
            if works and action == "hold":
                holds.append(answer["id"])
            elif works and action in ("transfer", "capture"):
                payments.append(answer["id"] if action == "transfer" else answer["transfer_id"])
        assert {name: ledger.balance(name) for name in NAMES} == model.money
        assert ledger.problems() == []
        ledger.db.execute("set constraints all immediate")
    finally:
        ledger.db.execute("rollback")
