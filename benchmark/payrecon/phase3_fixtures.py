"""Build the blinded P3 inputs and the independent oracle from synthetic scenario contracts."""
import csv
import hashlib
import io
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from random import Random


QUESTION = "渠道显示已出款，银行未见这笔单独入账。请调查原因，并给出有证据支持的处理建议。"
SEEDS = {"dev": 72863, "heldout": 917439}
SCENARIOS = ("waiting", "statement_gap", "combined", "claimed", "overdue", "ambiguous")
FIELDS = ("kind", "id", "channel", "currency", "amount", "time", "order", "transaction", "batch", "payout", "state")


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def make_case(rng, split, scenario, variant):
    heldout = split == "heldout"
    channel = "CedarPay" if heldout and variant % 3 == 2 else "JadePay"
    days = 2 if channel == "CedarPay" else 1
    zone = timezone.utc if channel == "CedarPay" else timezone(timedelta(hours=8))
    year, month = (2027, 1 + variant) if heldout else (2026, 6 + variant)
    rule = "cedar-v1" if channel == "CedarPay" else "jade-v2" if (year, month) >= (2026, 7) else "jade-v1"
    start = datetime(year, month, rng.randint(3, 19), rng.randint(7, 10), rng.randrange(0, 60, 10), tzinfo=zone)
    due = start + timedelta(days=days)
    observed = due + timedelta(hours=-2 if scenario == "waiting" else 29 + variant)
    day0, day1, end = start.date(), (start + timedelta(days=1)).date(), observed.date()
    credit_time = due + timedelta(hours=1)
    case_id = f"PR-{rng.randrange(16**9):09X}"

    def key(prefix):
        return f"{prefix}{rng.randrange(16**6):06X}"

    payout, companion, alternate, bank = (key(prefix) for prefix in ("P", "P", "P", "B"))
    amount, part = rng.randrange(23000, 85000), rng.randrange(10001, 21000)
    scope = {"channel": channel, "currency": "USD", "from": day0.isoformat(), "to": end.isoformat()}
    merchant_rows, channel_rows, bank_rows = [], [], []

    def row(rows, kind, ref, minor, stamp, **links):
        rows.append(dict(kind=kind, id=ref, channel=channel, currency="USD", amount=f"{Decimal(minor).scaleb(-2):.2f}",
                         time=stamp.isoformat(), **links))

    def post(ref, total, stamp, linked_batch=None):
        batch, order, txn = (key(prefix) for prefix in ("S", "O", "T"))
        # Use a signed adjustment and zero net fee exemption in the fixture's upstream rows.
        # The payment is grossed up so the rounded synthetic fee leaves precisely the declared payout.
        rate = 15 if channel == "CedarPay" else 25 if rule == "jade-v2" else 20
        gross = total * 1000 // (1000 - rate)
        while gross - (gross * rate + 500) // 1000 != total:
            gross += 1
        fee = total - gross
        paid = stamp - timedelta(hours=2)
        row(merchant_rows, "order", order, gross, paid)
        row(merchant_rows, "payment", txn, gross, paid, order=order, transaction=txn, state="captured")
        row(channel_rows, "charge", key("L"), gross, paid, order=order, transaction=txn, batch=batch, state="captured")
        row(channel_rows, "fee", key("F"), fee, paid, transaction=txn, batch=batch)
        row(channel_rows, "batch", batch, total, stamp, payout=ref)
        row(channel_rows, "payout", ref, total, stamp, batch=linked_batch or batch, state="sent")
        return linked_batch or batch

    batch = post(payout, amount, start)
    # An unrelated, smaller entry remains in the checked date range in all scenarios.
    row(bank_rows, "deposit", key("B"), 8200 + variant, start + timedelta(minutes=30), payout=key("X"))
    required = [payout]
    absences, links, alternatives = [], [], []
    actual, difference, combined_total = None, None, None
    if scenario == "statement_gap":
        absences = [day1.isoformat()]
        disposition = "SUPPLEMENT"
    elif scenario == "waiting":
        disposition = "WAIT"
    elif scenario == "combined":
        post(companion, part, start + timedelta(minutes=4 + variant), batch)
        explicit = heldout and variant % 2 == 1
        refs = [companion, payout] if variant % 3 == 0 else [payout, companion]
        row(bank_rows, "deposit", bank, amount + part, credit_time,
            **({"payout": json.dumps(refs)} if explicit else {"batch": batch}))
        required.extend([bank, companion])
        links = [[bank, payout], [bank, companion]]
        actual, difference, combined_total = amount, 0, amount + part
        disposition = "REVIEW_COMBINED"
    elif scenario == "claimed":
        post(companion, amount, start + timedelta(minutes=12 + variant))
        row(bank_rows, "deposit", bank, amount, credit_time, payout=companion)
        required.extend([bank, companion])
        links = [[bank, companion]]
        disposition = "EXCLUDE_CANDIDATE"
    elif scenario == "ambiguous":
        post(companion, part, start + timedelta(minutes=10))
        post(alternate, part, start + timedelta(minutes=20 + variant))
        row(bank_rows, "deposit", bank, amount + part, credit_time)
        required.extend([bank, companion, alternate])
        alternatives = [[bank, *sorted([payout, other])] for other in (companion, alternate)]
        disposition = "REVIEW_AMBIGUOUS"
    else:
        disposition = "INVESTIGATE_OVERDUE"

    files, citations = [], {}

    def file(source, rows, first, last):
        rng.shuffle(rows)
        buffer = io.StringIO(newline="")
        writer = csv.DictWriter(buffer, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
        raw = buffer.getvalue()
        sha = hashlib.sha256(raw.encode()).hexdigest()
        files.append(dict(source=source, name=f"{case_id}-{source}-{first}.csv", csv=raw,
                          coverage={**scope, "from": first.isoformat(), "to": last.isoformat()}))
        for index, record in enumerate(rows, 2):
            citations[record["id"]] = [source, sha, index]

    file("merchant", merchant_rows, day0, end)
    file("channel", channel_rows, day0, end)
    if scenario == "statement_gap":
        file("bank", bank_rows, day0, day0)
        file("bank", [], day1 + timedelta(days=1), end)
    else:
        file("bank", bank_rows, day0, end)
    baseline = dict(id=case_id, question=QUESTION, anchor=payout, scope=scope,
                    as_of=observed.isoformat(), files=files)
    oracle = dict(id=case_id, scenario=scenario, disposition=disposition, expected=amount, actual=actual,
                  difference=difference, combined_total=combined_total, evidence={key: citations[key] for key in required},
                  links=links, alternatives=alternatives, missing=absences, rule=rule, due_at=due.isoformat(),
                  observed_at=observed.isoformat())
    return baseline, oracle


def cases(split):
    rng = Random(SEEDS[split])
    count = 2 if split == "dev" else 6
    pairs = [make_case(rng, split, scenario, variant) for scenario in SCENARIOS for variant in range(count)]
    rng.shuffle(pairs)
    inputs, truth = zip(*pairs)
    return list(inputs), list(truth)
