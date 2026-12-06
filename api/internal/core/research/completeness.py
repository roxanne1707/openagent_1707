"""Bounded extractive coverage checks for named comparisons of numeric specifications."""
import re

import tiktoken

from .evidence import registry, verify


METRICS = {
    "audit retention": (r"audit|审计", r"retention|retain|保留|留存", r"(\d+)\s*(?:days?\b|天)"),
    "build concurrency": (r"build|构建", r"concurren|并发", r"(\d+)\s*(?:concurrent builds?\b|个?并发构建)"),
}
NAME = r"[A-Z][A-Za-z0-9_-]*(?: [A-Z][A-Za-z0-9_-]*){0,2}"


def requirements(question):
    if not re.search(r"compare|contrast|\bvs\.?\b|比较|对比", question, re.I):
        return []
    attributes = [name for name, (a, b, _) in METRICS.items()
                  if re.search(a, question, re.I) and re.search(b, question, re.I)]
    # A question can start with "Compare A and B" or put names after the attribute.
    body = re.sub(r"^(?:compare|contrast)\s+", "", question, flags=re.I)
    separator = r"\s*(?:,\s*(?:and\s+)?|、|and\s+|vs\.?\s+|和|与)\s*"
    group = re.search(fr"(?<![A-Za-z0-9_-]){NAME}(?:{separator}{NAME})+", body)
    if not group or not attributes:
        return []
    subjects = list(dict.fromkeys(re.split(separator, group[0])))
    if not 2 <= len(subjects) <= 4:
        return []
    return [(subject, metric) for subject in subjects for metric in attributes]


def references(subject, metric, evidence):
    a, b, value = METRICS[metric]
    name = re.compile(r"(?<![A-Za-z0-9_-])" + re.escape(subject) + r"(?![A-Za-z0-9_-])", re.I)
    refs = []
    for key, source in evidence.items():
        for sentence in re.split(r"(?<=[.!?。！？])\s+|(?<=[。！？])|\n+", source["text"]):
            quote = sentence.strip()
            amount = re.search(value, quote, re.I)
            # Only extract simple affirmative, single-value specifications.
            prefix = quote[:match.start()] if (match := name.search(quote)) else None
            named_subject = prefix == "" or (prefix and re.fullmatch(r"(?:[A-Z][\w-]* ){1,2}", prefix))
            if (amount and named_subject and re.search(a, quote, re.I) and re.search(b, quote, re.I)
                    and len(re.findall(r"\d+", quote)) == 1
                    and not re.search(r"\b(?:not|may|formerly|previously|if|or|and|estimated)\b|不|曾|可能|如果", quote, re.I)):
                refs.append((int(amount[1]), {"id": key, "quote": quote}))
    return refs


def validate(question, verified, evidence, search, max_rounds=1, token_budget=512):
    items = requirements(question)
    if not items:
        return None
    encoding = tiktoken.get_encoding("cl100k_base")
    audit = dict(items=[], rounds=0, extra_search_calls=0, extra_model_calls=0,
                 extra_model_tokens=0, text_tokens=0, token_budget=token_budget, max_rounds=max_rounds)
    traces = {item: [] for item in items}

    def debit(text):
        cost = len(encoding.encode_ordinary(text))
        if audit["text_tokens"] + cost > token_budget:
            return False
        audit["text_tokens"] += cost
        return True

    for item in items:
        if references(*item, evidence):
            continue
        if max_rounds < 1 or not debit(" ".join(item)):
            traces[item].append("search_budget_exhausted")
            continue
        audit["rounds"] = 1
        audit["extra_search_calls"] += 1
        traces[item].append("missing_evidence_targeted_search")
        try:
            hits = search(" ".join(item))
        except Exception as exc:
            traces[item].append("search_failed:" + type(exc).__name__)
            continue
        # Reuse registry ordering so existing citation IDs remain stable.
        merged = registry([*evidence.values(), *hits])
        evidence.update({key: row for key, row in merged.items() if key not in evidence})

    for subject, metric in items:
        trace = traces[subject, metric]
        matches = references(subject, metric, evidence)
        refs = [ref for _, ref in matches]
        quotes = {ref["quote"] for ref in refs}
        existing = [c for c in verified if c["text"] in quotes]
        if len({value for value, _ in matches}) > 1:
            status = "conflict"
            trace.append("incompatible_source_values")
            disputed = [c for c in verified if c in existing or any(ref in refs for ref in c["support"])]
            for claim in disputed:
                verified.remove(claim)
            summary = verify(f"{subject} ({metric}): 来源数值冲突。", refs, [], evidence)
            summary["status"] = "CONTRADICTED"
            verified.append(summary)
        elif not refs:
            status = "missing"
            trace.append("no_confirming_source")
        elif any(c["status"] == "SUPPORTED" for c in existing):
            status = "covered"
        elif existing:
            status = "needs_review"
            trace.append("prior_review_unresolved")
        elif max_rounds >= 1 and debit(refs[0]["quote"]):
            audit["rounds"] = 1
            trace.append("omitted_answer_restored_from_quote")
            claim = verify(refs[0]["quote"], [refs[0]], [], evidence)
            verified.append(claim)
            status = "covered" if claim["status"] == "SUPPORTED" else "needs_review"
        else:
            status = "missing"
            trace.append("repair_budget_exhausted")
        audit["items"].append(dict(subject=subject, attribute=metric, evidence=refs, status=status, trace=trace))
    return audit
