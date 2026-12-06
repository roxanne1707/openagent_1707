"""Server-owned sentence references for small local language models."""
import re
from pydantic import BaseModel, Field

class Selection(BaseModel):
    sentence_ids: list[int] = Field(max_length=6, description="Indices of sentences that directly answer the question; [] if absent")

def sentences(evidence):
    rows = []
    for key, source in evidence.items():
        for part in re.split(r"(?<=[.!?])\s+|(?<=[。！？])|\n+", source["text"]):
            quote = part.strip()
            if quote and len(quote) <= 700:
                rows.append(dict(index=len(rows), id=key, text=quote))
                if len(rows) == 50:
                    return rows
    return rows

def relevant_sentences(rows, question, scorer):
    if not rows:
        return []
    scores = scorer.predict([(question, row["text"]) for row in rows])
    # Zero is the decision boundary of the selected MS MARCO logit model.
    kept = [row for row, score in zip(rows, scores, strict=True) if float(score) >= 0]
    return [{**row, "index": i} for i, row in enumerate(kept)]


def make_draft(indices, rows):
    claims = []
    for i in dict.fromkeys(indices):
        if not 0 <= i < len(rows):
            raise ValueError("Selected sentence does not exist")
        row = rows[i]
        claims.append(dict(text=row["text"], support=[dict(id=row["id"],quote=row["text"])]))
    return {"claims": claims or [dict(text="来源中缺少直接回答该问题的原文。",support=[])]}

