"""Local HTTP comparisons and paired component ablations. Run with PYTHONPATH=api."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import requests

from internal.core.research.completeness import validate
from internal.core.research.memory import Memory
from internal.core.research.planning import Plan, Task, run_plan

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "benchmark/results/final-experiments.json"
BASE = "http://127.0.0.1:5001"
QUESTIONS = [
    ("Compare the audit retention periods of Aster Core and Aster Plus. Cite the exact sentences.",
     ["Aster Core retains audit logs for 7 days.", "Aster Plus retains audit logs for 30 days."]),
    ("Compare the build concurrency limits for Aster Core and Aster Plus. Cite the exact sentences.",
     ["Aster Core permits 4 concurrent builds.", "Aster Plus permits 12 concurrent builds."]),
]
rows = []


def record(exp, arm, sample, started, ok, tokens, **extra):
    rows.append(dict(exp=exp, arm=arm, sample=sample, seconds=round(perf_counter()-started, 6),
                     success=bool(ok), model_tokens=tokens, **extra))
    OUT.write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf8")


def components():
    for case, valid, repair in [("direct", {"primary"}, "alternate"), ("recoverable", {"alternate"}, "alternate"),
                                 ("absent", set(), "alternate")]:
        for retries in (0, 2):
            start = perf_counter()
            plan = Plan(tasks=[Task(id="lookup", query="primary")])
            state = run_plan(plan, lambda t, _: ["fact"] if t.query in valid else [], lambda *_: repair, max_replans=retries)
            record("E3", "dynamic" if retries else "fixed", case, start, state["status"] == "completed", 0,
                   calls=state["calls"], replans=state["replans"], terminal=state["status"])
    with TemporaryDirectory() as directory:
        for enabled in (False, True):
            for preference in ("concise", "detailed", "table"):
                start = perf_counter()
                args = (Path(directory)/"memory.sqlite", preference, "app", enabled)
                Memory(*args).preference(preference)
                recalled = Memory(*args).recall("audit")
                record("E5", "memory" if enabled else "off", preference, start,
                       any(x["value"] == preference for x in recalled), 0, recalled=len(recalled))
    reports = json.loads((OUT.parent/"local-research-advanced.json").read_text(encoding="utf8"))
    for i, report in enumerate(reports):
        for enabled in (False, True):
            start = perf_counter()
            claims = [dict(c) for c in report["claims"]]
            audit = validate(QUESTIONS[0][0], claims, report["evidence"], lambda _: []) if enabled else None
            hits = sum(any(c["text"] == gold and c["status"] == "SUPPORTED" for c in claims) for gold in QUESTIONS[0][1])
            record("E6", "repair" if enabled else "off", str(i), start, hits == 2, 0,
                   facts=hits, audit=audit)


def live():
    demo = json.loads((ROOT/"api/tmp/pro-demo.json").read_text(encoding="utf8"))
    local = requests.Session()
    local.trust_env = False
    login = local.post(BASE+"/auth/password-login", json={k:demo[k] for k in ("email","password")}, timeout=30)
    headers = {"Authorization": "Bearer "+login.json()["data"]["access_token"]}
    for question, gold in QUESTIONS:
        for single in (True, False):
            start = perf_counter()
            response = local.post(BASE+"/apps/"+demo["app_id"]+"/research", headers=headers,
                                  json={"query":question, "single":single}, timeout=480).json()
            if response["code"] != "success":
                raise RuntimeError(response["message"])
            data = response["data"]
            calls = data["model_calls"]
            tokens = sum(c["tokens"] for c in calls) if all(c["tokens"] is not None for c in calls) else None
            supported = [c for c in data["claims"] if c["status"] == "SUPPORTED"]
            hits = sum(any(c["text"] == g and any(ref["quote"] == g and g in data["evidence"][ref["id"]]["text"]
                       for ref in c["support"]) for c in supported) for g in gold)
            record("E2", "single" if single else "multi", question, start, hits == 2, tokens,
                   facts=hits, claims=data["claims"], coverage=data["completeness"], roles=[c["role"] for c in calls],
                   status=data["status"], execution=data["execution"], recalled=data["recalled"])
        # Both E4 arms see the same source passages. Request verbatim quotes in the ordinary report too.
        passages = [v["text"] for v in data["evidence"].values()]
        trusted = rows[-1]
        rows.append({**trusted, "exp":"E4", "arm":"trusted"})
        start = perf_counter()
        response = local.post("http://127.0.0.1:8091/v1/chat/completions", json={
            "model":"qwen-local", "temperature":0, "max_tokens":512, "messages":[
                {"role":"system","content":"Answer using only the provided material. Quote the exact supporting sentences."},
                {"role":"user","content":question+"\n"+"\n".join(passages)}]}, timeout=240).json()
        answer = response["choices"][0]["message"]["content"]
        hits = sum(g in answer for g in gold)
        record("E4", "ordinary", question, start, hits == 2, response["usage"]["total_tokens"],
               facts=hits, answer=answer)


if __name__ == "__main__":
    components()
    live()
