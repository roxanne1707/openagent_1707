"""Compare the two deployed retrieval strategies on the local synthetic handbooks."""
import json
from pathlib import Path
from time import perf_counter

from app.http.app import app, injector
from internal.model import Dataset
from internal.service import AccountService, RetrievalService

root = Path(__file__).resolve().parents[1]
demo = json.loads((root / "api/tmp/pro-demo.json").read_text(encoding="utf8"))
rows = []
with app.app_context():
    service = injector.get(RetrievalService)
    owner = injector.get(AccountService).get_account_by_email(demo["email"]).id
    ds = service.db.session.query(Dataset).filter_by(account_id=owner, name="Aster · 本地合成手册").one()
    for tier in ("Core", "Plus"):
        for metric in ("audit retention", "concurrent builds"):
            q = f"Aster {tier} {metric}"
            for mode in ("hybrid", "advanced"):
                start = perf_counter()
                docs = service.search_in_datasets([ds.id], q, owner, retrieval_strategy=mode, k=1)
                rows.append(dict(query=q, strategy=mode, top1=bool(docs and f"Aster {tier}" in docs[0].page_content),
                                 seconds=perf_counter()-start, model_tokens=0))
(root/"benchmark/results/live-retrieval.json").write_text(json.dumps(rows, indent=2), encoding="utf8")
