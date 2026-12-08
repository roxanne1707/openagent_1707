"""Only synthetic rules and procedures are vectorized. Transactions stay in the ledger."""
import json
import os
from uuid import NAMESPACE_URL, uuid5

from langchain_core.documents import Document
from weaviate.classes.config import Configure, DataType, Property, Tokenization
from weaviate.classes.query import Filter
from weaviate.exceptions import WeaviateConnectionError, WeaviateQueryError

from internal.core.research.retrieval import fuse, local_encoder
from internal.service.embeddings_service import LocalMiniLMEmbeddings
from .reconcile import RULES

COLLECTION = "PayReconSyntheticRules"


def documents():
    for rule in RULES:
        yield rule["version"], rule["version"], "Synthetic settlement contract " + json.dumps(rule,sort_keys=True)
    yield "sop-v1", "global", "Reconciliation SOP: verify statement coverage before concluding a bank deposit is missing. Never move money."
    yield "lifecycle-v1", "global", "A capture, refund, chargeback, signed settlement adjustment, payout and deposit are separate accounting events."
    yield "casebook-v1", "global", "Synthetic training example: a truncated bank reference requires corroborating evidence and human review."


def index(client):
    model = LocalMiniLMEmbeddings(os.environ["OPENAGENT_MINILM_DIR"])
    if not client.collections.exists(COLLECTION):
        props = [Property(name="text",data_type=DataType.TEXT),
                 Property(name="version",data_type=DataType.TEXT,tokenization=Tokenization.FIELD),
                 Property(name="segment_id",data_type=DataType.TEXT,tokenization=Tokenization.FIELD)]
        client.collections.create(COLLECTION,properties=props,vectorizer_config=Configure.Vectorizer.none())
    c=client.collections.get(COLLECTION)
    for key,version,text in documents():
        uid=uuid5(NAMESPACE_URL,COLLECTION+key)
        write=c.data.replace if c.data.exists(uid) else c.data.insert
        write(uuid=uid,properties=dict(text=text,version=version,segment_id=key),vector=model.embed_query(text))


def lookup(client, query, version):
    model=LocalMiniLMEmbeddings(os.environ["OPENAGENT_MINILM_DIR"])
    c=client.collections.get(COLLECTION)
    scope=Filter.by_property("version").contains_any(["global"]+([version] if version else []))
    allowed={key:(revision,text) for key,revision,text in documents() if revision in ("global",version)}
    results=[c.query.near_vector(model.embed_query(query),filters=scope,limit=4),
             c.query.bm25(query,query_properties=["text"],filters=scope,limit=4)]
    docs=fuse([[Document(page_content=h.properties["text"],metadata={"segment_id":h.properties["segment_id"]})
                for h in response.objects
                if allowed.get(h.properties.get("segment_id"))==
                (h.properties.get("version"),h.properties.get("text"))] for response in results])
    if docs and os.getenv("OPENAGENT_CROSS_ENCODER_DIR"):
        scores=local_encoder(os.environ["OPENAGENT_CROSS_ENCODER_DIR"]).predict([(query,d.page_content) for d in docs])
        docs=[d for _,d in sorted(zip(scores,docs),key=lambda pair:-float(pair[0]))]
    return [dict(id=d.metadata["segment_id"],text=d.page_content,source="indexed_rules") for d in docs]


def approved_lookup(query, version, search):
    try:
        found=search(query,version)
    except (ConnectionError,TimeoutError,KeyError,OSError,WeaviateConnectionError,WeaviateQueryError):
        found=[]
    allowed={key:text for key,scope,text in documents() if scope in ("global",version)}
    verified=[row for row in found if allowed.get(row.get("id"))==row.get("text") and row.get("id") in allowed]
    if verified:
        return verified
    return [dict(id=key,text=text,source="structured_rule_fallback") for key,text in allowed.items()]
