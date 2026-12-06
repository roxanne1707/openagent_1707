"""Dependency scheduler for read-only knowledge tasks."""
from concurrent.futures import ThreadPoolExecutor
from time import perf_counter
from pydantic import BaseModel, Field, model_validator


class Task(BaseModel):
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,32}$")
    query: str = Field(min_length=1, max_length=500)
    needs: list[str] = Field(default_factory=list, max_length=8)
    min_sources: int = Field(default=1, ge=1, le=4)


class Plan(BaseModel):
    tasks: list[Task] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def validate_graph(self):
        remaining = {t.id: set(t.needs) for t in self.tasks}
        if len(remaining) != len(self.tasks):
            raise ValueError("Duplicate task IDs")
        done = set()
        while remaining:
            ready = [key for key, deps in remaining.items() if deps <= done]
            if not ready:
                raise ValueError("Unresolved dependency or cycle")
            for key in ready:
                del remaining[key]
                done.add(key)
        return self


def run_plan(plan, execute, repair, budget=10, max_replans=2):
    started = perf_counter()
    results, history, failed = {}, [], set()
    pending = {t.id: t.model_copy(deep=True) for t in plan.tasks}
    calls = replans = 0
    with ThreadPoolExecutor(max_workers=3) as pool:
        while pending and calls < budget:
            wave = [t for t in pending.values() if all(k in results for k in t.needs)][:budget-calls]
            if not wave:
                break
            jobs = [(t, pool.submit(execute, t, {k: results[k] for k in t.needs})) for t in wave]
            calls += len(jobs)
            for task, job in jobs:
                reason = "no_evidence"
                try:
                    value = job.result()
                except Exception as exc:
                    reason = type(exc).__name__
                    value = None
                if value and task.min_sources > 1:
                    source_ids = {row["document_id"] for row in value if isinstance(row, dict) and row.get("document_id")}
                    if len(source_ids) < task.min_sources:
                        reason, value = "insufficient_independent_documents", None
                if value:
                    results[task.id] = value
                    history.append(dict(id=task.id, query=task.query, status="completed"))
                elif replans < min(2, max_replans) and calls < budget:
                    replans += 1
                    new_query = repair(task, reason)
                    if isinstance(new_query, str) and 0 < len(new_query.strip()) <= 500 and new_query.strip() != task.query:
                        history.append(dict(id=task.id, query=task.query, reason=reason, status="replanned", replacement=new_query.strip()))
                        task.query = new_query.strip()
                        continue
                    failed.add(task.id)
                else:
                    failed.add(task.id)
                if task.id in failed:
                    history.append(dict(id=task.id, query=task.query, reason=reason, status="failed"))
                del pending[task.id]
    return dict(plan=plan.model_dump(), results=results, history=history, blocked=list(pending),
                status="completed" if len(results)==len(plan.tasks) else "incomplete",
                calls=calls, replans=replans, elapsed_ms=round((perf_counter()-started)*1000, 2))

