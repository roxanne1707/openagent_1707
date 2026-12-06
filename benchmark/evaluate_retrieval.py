"""Reproduce the local English retrieval benchmark. Run from the repository root."""
import json
import math
import sqlite3
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter

import jieba.analyse
import numpy as np
import tiktoken
from langchain_core.documents import Document
from internal.core.research.local_models import LocalEncoder
from internal.core.research.retrieval import compress, fuse, rewrite
from internal.entity.jieba_entity import STOPWORD_SET

root = Path(__file__).resolve().parents[1]
out = root / "benchmark" / "results"
assets = root / "api" / "tmp" / "native"
fields = [
    ("retention", "Audit events remain available for {} days.", "How long are audit logs kept for {}?", 7),
    ("concurrency", "{} build jobs may execute at the same time.", "What is the parallel job limit for {}?", 2),
    ("timeout", "An idle connection is closed after {} minutes.", "When does {} disconnect an inactive client?", 5),
    ("archive", "Offline snapshots are rotated every {} hours.", "How often does {} rotate its backups?", 6),
    ("quota", "Each workspace can store {} gigabytes of artifacts.", "What storage allowance does {} provide?", 10),
]

def fixture():
    docs, cases = [], []
    for i, product in enumerate(("Aster", "Birch", "Cedar", "Elm", "Maple", "Larch",
                                  "Juniper", "Willow", "Ash", "Poplar", "Spruce", "Alder")):
        for tier, multiplier in (("Core", 1), ("Plus", 2)):
            name = f"{product} {tier}"
            for f, (key, passage, question, base) in enumerate(fields):
                number = (i + 1 + f) * base * multiplier
                segment = f"{product}-{tier}-{key}"
                answer = passage.format(number)
                doc = Document(page_content=f"{name} operations handbook. {answer}",
                               metadata={"document_id": name, "segment_id": segment})
                docs.append(doc)
                cases.append(dict(question=question.format(name), answer=answer, document=name, gold=[segment]))
    return docs, cases

def main():
    out.mkdir(exist_ok=True)
    docs, cases = fixture()
    (out / "retrieval-fixture.json").write_text(json.dumps({"segments": [dict(text=d.page_content, **d.metadata) for d in docs], "questions": cases}, indent=2), encoding="utf-8")
    dense, cross = LocalEncoder(assets / "dense"), LocalEncoder(assets / "reranker")
    tokens = tiktoken.get_encoding("cl100k_base")
    matrix = np.concatenate([dense.embed([d.page_content for d in docs[i:i+24]]) for i in range(0,len(docs),24)])
    db = sqlite3.connect(":memory:")
    db.execute("create virtual table passages using fts5(content)")
    db.executemany("insert into passages(rowid,content) values(?,?)", [(i+1,d.page_content) for i,d in enumerate(docs)])
    jieba.analyse.default_tfidf.stop_words = STOPWORD_SET
    postings = defaultdict(list)
    for i, doc in enumerate(docs):
        for term in jieba.analyse.extract_tags(doc.page_content, topK=10):
            postings[term].append(i)
    records = []
    for case in cases:
        q = rewrite(case["question"])
        start = perf_counter()
        dense_ids = np.argsort(-(matrix @ dense.embed([q])[0]))[:40]
        dense_rank = [docs[i] for i in dense_ids]
        dense_time = perf_counter()-start
        start = perf_counter()
        query_keys = set(jieba.analyse.extract_tags(q, topK=10))
        ids = Counter(i for key, rows in postings.items() if key in query_keys for i in rows)
        keyword = [docs[i] for i, _ in ids.most_common(40)]
        keyword_time = perf_counter()-start
        start = perf_counter()
        import re
        expression = " OR ".join('"' + w + '"' for w in re.findall(r"[a-z0-9]+", q.lower()))
        lexical = [docs[i-1] for i, in db.execute("select rowid from passages where passages match ? order by rank limit 40", (expression,))]
        advanced = fuse([dense_rank, lexical])
        advanced_time = perf_counter()-start + dense_time
        start = perf_counter()
        original = fuse([dense_rank[:10], keyword[:10]])
        original_time = perf_counter()-start + keyword_time + dense_time
        start = perf_counter()
        # Same candidate pool as the advanced branch; score batches to bound RAM.
        scored = []
        for i in range(0,len(advanced),16):
            group = advanced[i:i+16]
            scored.extend(zip(cross.predict([(q,d.page_content) for d in group]),group))
        reranked = [d for _,d in sorted(scored, key=lambda pair: -float(pair[0]))]
        rerank_time = perf_counter()-start + advanced_time
        for name, rank, elapsed in (("keyword",keyword,keyword_time),("original_hybrid_replica",original,original_time),
                                     ("advanced_local",advanced,advanced_time),("advanced_local_cross",reranked,rerank_time)):
            ids = [d.metadata["segment_id"] for d in rank[:10]]
            gold = case["gold"][0]
            pos = ids.index(gold)+1 if gold in ids else None
            context = "\n".join(compress(d.page_content,q,1400) for d in rank[:5])
            records.append(dict(strategy=name, query=q, rank=pos, recall5=int(bool(pos and pos<=5)),
                                rr10=1/pos if pos else 0, ndcg10=1/math.log2(pos+1) if pos else 0,
                                ms=round(elapsed*1000,4), context_tokens=len(tokens.encode(context))))
    metrics = {}
    for strategy in dict.fromkeys(r["strategy"] for r in records):
        group = [r for r in records if r["strategy"] == strategy]
        metrics[strategy] = {k:round(statistics.mean(d[k] for d in group),4)
                             for k in ("recall5","rr10","ndcg10","ms","context_tokens")}
        metrics[strategy]["p95_ms"] = round(float(np.percentile([r["ms"] for r in group],95)),4)
    result = dict(date=datetime.now(timezone.utc).isoformat(), cases=len(cases), metrics=metrics, raw=records,
                  generator="12 product names x 2 tiers x 5 attributes, single relevant segment", paid_calls=0)
    (out / "retrieval.json").write_text(json.dumps(result,indent=2),encoding="utf-8")
    print(json.dumps(metrics,indent=2))

if __name__ == "__main__":
    main()

