"""Load two synthetic, inspectable source documents into the local demo account."""
import hashlib
import json
import os
from collections import defaultdict
from pathlib import Path
from uuid import UUID, uuid4
from urllib.parse import urlparse
from app.http.app import app, injector
from internal.core.file_extractor.file_extractor import FileExtractor
from internal.extension.database_extension import db
from internal.model import App, Dataset, Document, Segment, ProcessRule, UploadFile, KeywordTable
from internal.service import AccountService, JiebaService

directory = Path(__file__).resolve().parents[1] / "tmp"
demo = json.loads((directory / "pro-demo.json").read_text(encoding="utf-8"))
sources = {
    "Core": "Aster Core retains audit logs for 7 days. Aster Core permits 4 concurrent builds.",
    "Plus": "Aster Plus retains audit logs for 30 days. Aster Plus permits 12 concurrent builds.",
}
with app.app_context():
    uri = urlparse(app.config["SQLALCHEMY_DATABASE_URI"])
    assert (uri.hostname,uri.path) == ("127.0.0.1", "/llmops")
    account = injector.get(AccountService).get_account_by_email(demo["email"])
    studio = db.session.query(App).filter_by(id=UUID(demo["app_id"]), account_id=account.id).one()
    collection = db.session.query(Dataset).filter_by(account_id=account.id, name="Aster · 本地合成手册").one_or_none()
    if collection is None:
        collection = Dataset(account_id=account.id,name="Aster · 本地合成手册",description="本地演示用虚构产品资料")
        db.session.add(collection)
        db.session.flush()
        rule = ProcessRule(account_id=account.id, dataset_id=collection.id, mode="automatic")
        db.session.add(rule)
        db.session.flush()
        mapping = defaultdict(list)
        for i,(tier, sentence) in enumerate(sources.items(),1):
            src = directory / f"aster-{tier.lower()}.txt"
            src.write_text(sentence, encoding="ascii")
            text = FileExtractor.load_from_file(str(src), return_text=True, is_unstructured=False)
            digest = hashlib.sha256(text.encode()).hexdigest()
            upload = UploadFile(account_id=account.id,name=src.name,key=src.name,size=len(text),extension="txt",mime_type="text/plain",hash=digest)
            db.session.add(upload)
            db.session.flush()
            document = Document(account_id=account.id, dataset_id=collection.id, upload_file_id=upload.id,
                                process_rule_id=rule.id, name=src.name, status="completed", enabled=True,
                                position=i,character_count=len(text))
            db.session.add(document)
            db.session.flush()
            keywords = injector.get(JiebaService).extract_keywords(text,10)
            segment = Segment(account_id=account.id, dataset_id=collection.id, document_id=document.id,
                              node_id=uuid4(),content=text,keywords=keywords,status="completed",enabled=True,hash=digest,
                              character_count=len(text), token_count=len(text.split()))
            db.session.add(segment)
            db.session.flush()
            for term in keywords:
                mapping[term].append(str(segment.id))
        db.session.add(KeywordTable(dataset_id=collection.id, keyword_table=dict(mapping)))
    draft = studio.draft_app_config
    draft.datasets = list(dict.fromkeys([*draft.datasets, str(collection.id)]))
    draft.model_config = {"provider":"openai","model":"qwen-local","parameters":{"temperature":0.0,"max_tokens":512}}
    strategy = os.getenv("OPENAGENT_RESEARCH_RETRIEVAL", "full_text")
    draft.retrieval_config = {**draft.retrieval_config,"retrieval_strategy":strategy}
    draft.suggested_after_answer = {"enable":False}
    db.session.commit()
    print(f"Demo sources ready; selected retrieval strategy: {strategy}.")

