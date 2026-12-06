"""Read-only research orchestration with server-owned source identifiers."""
import re
from pydantic import BaseModel, Field
from .planning import Plan, Task, run_plan
from .review import review, Draft
from .evidence import registry, verify
from .memory import topic_of
from .completeness import validate


class SearchQuery(BaseModel):
    query: str = Field(min_length=1, max_length=500)


def complex_question(question):
    return len(question) >= 100 or bool(re.search(r"compare|contrast|investigate|research|对比|比较|综述|调研|交叉验证", question, re.I))


def research(question, ask, search, memory, single=False):
    recalled = memory.recall(question)
    fallback = []
    coordinated = complex_question(question) and not single
    if coordinated:
        try:
            plan = Plan.model_validate(ask("planner", Plan, dict(question=question, memory=recalled)))
        except Exception:
            fallback.append("planner")
            plan = Plan(tasks=[Task(id="source", query=question[:500])])
    else:
        plan = Plan(tasks=[Task(id="source", query=question[:500])])

    def investigate(task, parents):
        query = task.query
        if coordinated:
            facts = [row["text"][:180] for rows in parents.values() for row in rows[:1]]
            try:
                query = SearchQuery.model_validate(ask("researcher", SearchQuery,
                          dict(question=question, query=query, prior_evidence=facts))).query
            except (ValueError, RuntimeError):
                query = task.query
        return search(query)

    def repair(task, reason):
        try:
            return SearchQuery.model_validate(ask("replanner", SearchQuery,
                     dict(failed_query=task.query, reason=reason, question=question))).query
        except Exception:
            return None

    execution = run_plan(plan, investigate, repair, max_replans=0 if single else 2)
    raw = execution.pop("results")
    evidence = registry(item for rows in raw.values() for item in rows)
    claims, findings = [], []
    if evidence:
        if not single:
            try:
                claims, findings = review(ask, question, evidence, recalled)
            except Exception:
                fallback.append("review")
        if not claims:
            try:
                claims = Draft.model_validate(ask("analyst", Draft, dict(question=question, evidence=evidence, memory=recalled))).model_dump()["claims"]
            except Exception:
                fallback.append("analysis")
        # An unavailable critic cannot certify an abstract claim.
    verified = []
    for i, claim in enumerate(claims):
        issues = [f for f in findings if f["index"] == i]
        counter = [ref for issue in issues for ref in issue["counter"]]
        literal = any(claim["text"].strip() == ref["quote"].strip() for ref in claim["support"])
        unresolved = bool(issues or ((single or "review" in fallback) and not literal))
        verified.append(verify(claim["text"], claim["support"], counter, evidence, unresolved))
    coverage = validate(question, verified, evidence, search)
    if not verified:
        verified.append(verify("证据不足以给出经审查的结论。", [], [], evidence))
    for index, item in enumerate(verified, 1):
        item["id"] = f"C{index}"
    complete = execution["status"] == "completed" and all(c["status"]=="SUPPORTED" for c in verified)
    if coverage:
        complete = complete and all(item["status"] == "covered" for item in coverage["items"])
    memory.episode(topic_of(question), "verified" if complete else "needs_more_sources")
    return dict(execution=execution, claims=verified, evidence=evidence, findings=findings,
                completeness=coverage, recalled=recalled, fallback=fallback, status="supported" if complete else "needs_review")

