"""Verify PayRecon rule retrieval against a fresh loopback Weaviate instance."""

import argparse
import json
import os
from pathlib import Path
from uuid import uuid4

import weaviate

from internal.payrecon import knowledge
from internal.service.embeddings_service import LocalMiniLMEmbeddings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dense", type=Path, required=True)
    parser.add_argument("--reranker", type=Path, required=True)
    parser.add_argument("--http-port", type=int, default=18080)
    parser.add_argument("--grpc-port", type=int, default=15051)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    os.environ["OPENAGENT_MINILM_DIR"] = str(args.dense.resolve(strict=True))
    os.environ["OPENAGENT_CROSS_ENCODER_DIR"] = str(args.reranker.resolve(strict=True))

    with weaviate.connect_to_local(port=args.http_port, grpc_port=args.grpc_port) as client:
        assert not client.collections.exists(knowledge.COLLECTION), "Use an empty test instance"
        knowledge.index(client)
        cases = []
        revisions = {version: text for _, version, text in knowledge.documents() if version != "global"}
        assert len(revisions) >= 2
        for version in revisions:
            matches = knowledge.approved_lookup(
                "Synthetic settlement contract " + version, version,
                lambda query, revision: knowledge.lookup(client, query, revision),
            )
            hits = {item["id"] for item in matches if item["source"] == "indexed_rules"}
            assert version in hits and not (set(revisions) - {version}) & hits
            cases.append({"rule": version, "hits": sorted(hits), "other_rule_excluded": True})

        version = next(iter(revisions))
        collection = client.collections.get(knowledge.COLLECTION)
        model = LocalMiniLMEmbeddings(os.environ["OPENAGENT_MINILM_DIR"])
        draft = "QA fixture: unapproved settlement draft"
        collection.data.insert(uuid=uuid4(), properties={"text": draft, "version": version, "segment_id": version},
                               vector=model.embed_query(draft))
        observed = collection.query.bm25(draft, query_properties=["text"], limit=4)
        assert any(hit.properties["text"] == draft for hit in observed.objects)
        filtered = knowledge.lookup(client, draft, version)
        assert filtered and all(item["text"] != draft for item in filtered)
        result = {"status": "PASS", "weaviate": client.get_meta()["version"], "data": "synthetic rules only",
                  "paths": ["local embeddings", "vector", "BM25", "RRF", "local cross encoder"],
                  "version_queries": cases, "unapproved_draft_excluded": True}
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2)
    print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
