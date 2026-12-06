from pydantic import BaseModel, Field


class Reference(BaseModel):
    id: str
    quote: str = Field(min_length=1, max_length=1400)


class Claim(BaseModel):
    text: str = Field(min_length=1, max_length=700)
    support: list[Reference] = Field(max_length=8)


class Draft(BaseModel):
    claims: list[Claim] = Field(min_length=1, max_length=12)


class Finding(BaseModel):
    index: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=600)
    counter: list[Reference] = Field(max_length=8)


class Critique(BaseModel):
    findings: list[Finding] = Field(max_length=12)


def review(ask, question, evidence, memory=None):
    payload = dict(question=question, evidence=evidence, memory=memory or [])
    for _ in range(2):
        draft = Draft.model_validate(ask("analyst", Draft, payload)).model_dump()
        critique = Critique.model_validate(ask("critic", Critique, dict(**payload, candidate=draft)))
        findings = [f.model_dump() for f in critique.findings]
        if any(f["index"] >= len(draft["claims"]) for f in findings):
            raise ValueError("Reviewer referenced a missing claim")
        if not findings:
            break
        payload.update(previous=draft, corrections=findings)
    return draft["claims"], findings

