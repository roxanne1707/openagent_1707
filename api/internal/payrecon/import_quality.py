"""Account-local import observability with integer-only amount statistics."""

from collections import Counter, defaultdict
from hashlib import sha256
import json

from .reconcile import rule_for


def request_digest(source, digest, mapping, scopes):
    ordered = sorted(json.dumps(scope,sort_keys=True) for scope in scopes)
    return sha256(json.dumps([source,digest,mapping,ordered],sort_keys=True).encode()).hexdigest()


def summarize(source, digest, rows, scopes, actor):
    per_currency = defaultdict(Counter)
    missing_refs = unknown_rules = expected_refs = 0
    dates = []
    for row in rows:
        per_currency[row.currency][row.kind] += row.amount
        dates.append(row.business_date)
        if row.kind in {"payment","charge","deposit","payout"}:
            expected_refs += 1
            missing_refs += (not row.payout if row.kind in {"deposit","payout"} else not row.transaction)
        unknown_rules += rule_for(row) is None
    return {
        "source":source, "sha256":digest, "parser":"csv-v2", "rows":len(rows),
        "period":{"from":min(dates,default=None),"to":max(dates,default=None)},
        "minor_totals_by_currency_and_kind":dict(per_currency),
        "missing_ref_rows":missing_refs, "reference_rows":expected_refs,
        "unknown_rule_rows":unknown_rules, "coverage_declarations":scopes,
        "uploader":actor, "revision":1,
    }
