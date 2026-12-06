"""Index the local Aster fixtures and exercise both Weaviate search paths."""
import json
import os
from pathlib import Path

from dotenv import dotenv_values
from weaviate.classes.config import Configure, DataType, Property, Tokenization
from weaviate.classes.query import Filter

root = Path(__file__).resolve().parents[1]
native = root / "tmp" / "native"
os.environ["OPENAGENT_MINILM_DIR"] = str(native / "dense")
os.environ["WEAVIATE_DATASET_COLLECTION"] = "DatasetMiniLM"

from app.http.app import app, injector
from internal.model import Dataset, Document, Segment
from internal.service import AccountService, RetrievalService


def main():
    config = dotenv_values(root / ".env")
    for key in ("WEAVIATE_HTTP_HOST", "WEAVIATE_GRPC_HOST"):
        if os.getenv(key, config.get(key)) not in {"localhost", "127.0.0.1"}:
            raise ValueError("This fixture loader requires a local Weaviate instance")
    demo = json.loads((root / "tmp" / "pro-demo.json").read_text(encoding="utf-8"))
    account = injector.get(AccountService).get_account_by_email(demo["email"])
    service = injector.get(RetrievalService)
    session = service.db.session
    dataset = session.query(Dataset).filter_by(account_id=account.id, name="Aster · 本地合成手册").one()
    rows = session.query(Segment).join(Document, Document.id == Segment.document_id).filter(
        Segment.dataset_id == dataset.id, Segment.account_id == account.id,
        Segment.enabled.is_(True), Document.enabled.is_(True),
        Segment.status == "completed", Document.status == "completed",
        Document.name.in_(["aster-core.txt", "aster-plus.txt"]),
    ).all()
    if len(rows) != 2:
        raise ValueError("Expected two active fixture segments")
    vectors = service.vector_database_service
    collections = vectors.weaviate.client.collections
    name = os.environ["WEAVIATE_DATASET_COLLECTION"]
    keys = ["account_id", "dataset_id", "document_id", "segment_id", "node_id"]
    if not collections.exists(name):
        properties = [Property(name="text", data_type=DataType.TEXT)]
        properties.extend(Property(name=k, data_type=DataType.TEXT, tokenization=Tokenization.FIELD) for k in keys)
        properties.extend(Property(name=k, data_type=DataType.BOOL) for k in ["document_enabled", "segment_enabled"])
        collections.create(name, properties=properties, vectorizer_config=Configure.Vectorizer.none())
    collection = vectors.collection
    model = vectors.embeddings_service.embeddings
    for row, vector in zip(rows, model.embed_documents([row.content for row in rows]), strict=True):
        properties = {k: str(getattr(row, k if k != "segment_id" else "id")) for k in keys}
        properties.update(text=row.content, document_enabled=True, segment_enabled=True)
        write = collection.data.replace if collection.data.exists(row.node_id) else collection.data.insert
        write(uuid=row.node_id, properties=properties, vector=vector)
    query = "How long are Aster audit logs retained?"
    expected = {str(row.id) for row in rows}
    scope = Filter.by_property("dataset_id").equal(str(dataset.id))
    for hits in [collection.query.near_vector(model.embed_query(query), filters=scope, limit=2),
                 collection.query.bm25(query, query_properties=["text"], filters=scope, limit=2)]:
        assert {hit.properties["segment_id"] for hit in hits.objects} == expected
    result = service.search_in_datasets([dataset.id], query, account.id, retrieval_strategy="advanced", k=2)
    assert {doc.metadata["segment_id"] for doc in result} == expected
    print("Two fixture segments verified by vector, BM25, and advanced retrieval.")


if __name__ == "__main__":
    with app.app_context():
        main()
