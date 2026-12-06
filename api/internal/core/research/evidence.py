from datetime import datetime, timezone
from hashlib import sha256
import re


def registry(passages):
    evidence, seen = {}, set()
    for passage in passages:
        key = tuple(passage[k] for k in ("dataset_id", "document_id", "segment_id", "text"))
        if key in seen or not all(key):
            continue
        seen.add(key)
        evidence[f"E{len(evidence)+1}"] = {
            **passage, "kind":"knowledge_segment",
            "retrieved_at":datetime.now(timezone.utc).isoformat(),
            "content_hash":sha256(passage["text"].encode()).hexdigest()
        }
    return evidence


def verify(text, support, counter, evidence, unresolved=False):
    def anchored(refs):
        return [r for r in refs if r["id"] in evidence and r["quote"].strip()
                and r["quote"] in evidence[r["id"]]["text"]]
    positive, proposed = anchored(support), anchored(counter)
    # A numeric discrepancy is verifiable when the surrounding statement is identical.
    # Other reported conflicts remain visible for review.
    def numeric_frame(value):
        value = " ".join(value.casefold().strip(" .。").split())
        pattern = r"(?<!\w)[+-]?\d+(?:\.\d+)?(?!\w)"
        return re.sub(pattern, "#", value), re.findall(pattern, value)

    frame, amounts = numeric_frame(text)
    negative = []
    for ref in proposed:
        other_frame, other_amounts = numeric_frame(ref["quote"])
        if amounts and frame == other_frame and amounts != other_amounts:
            negative.append(ref)
    if negative:
        status = "CONTRADICTED"
    elif positive and len(positive) == len(support) and not unresolved and not proposed:
        status = "SUPPORTED"
    else:
        status = "INSUFFICIENT"
    return dict(text=text, support=positive, counter=negative, status=status)

