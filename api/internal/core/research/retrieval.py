"""Ranking helpers for the optional advanced retrieval strategy."""
from functools import lru_cache
import re


def rewrite(query):
    return re.sub(r"^(?:请问|请帮我查一下|please find)\s*", "", " ".join(query.split()), flags=re.I).strip() or query


def fuse(rankings):
    scores, documents = {}, {}
    for ranking in rankings:
        seen = set()
        for rank, doc in enumerate(ranking, 1):
            key = str(doc.metadata["segment_id"])
            if key not in seen:
                seen.add(key)
                documents.setdefault(key, doc)
                scores[key] = scores.get(key, 0) + 1 / (60 + rank)
    return [documents[key] for key in sorted(scores, key=scores.get, reverse=True)]


def terms(text):
    return set(re.findall(r"[a-z0-9]+|[\u3400-\u9fff]", text.casefold()))


def compress(text, query, limit):
    if len(text) <= limit:
        return text
    words = terms(query)
    parts = re.split(r"(?<=[.!?。！？])\s*|\n+", text)
    order = sorted(range(len(parts)), key=lambda i: -len(terms(parts[i]) & words))
    selected, remaining = [], limit
    for i in order:
        if remaining <= 0:
            break
        part = parts[i].strip()[:remaining]
        if part:
            selected.append((i, part))
            remaining -= len(part) + 1
    return " ".join(p for _, p in sorted(selected))


@lru_cache(maxsize=1)
def local_encoder(directory):
    from pathlib import Path
    if (Path(directory) / "model_quint8_avx2.onnx").is_file():
        from .local_models import LocalEncoder
        return LocalEncoder(directory)
    from sentence_transformers import CrossEncoder
    return CrossEncoder(str(Path(directory).resolve(strict=True)), local_files_only=True,
                        trust_remote_code=False)


def advanced_search(service, semantic, datasets, query, k, encoder=None):
    from langchain_core.documents import Document
    from weaviate.classes.query import Filter
    query = rewrite(query)
    limit = min(60, max(k * 4, 12))
    semantic.search_kwargs["k"] = limit
    dense = semantic.invoke(query)
    allowed = Filter.all_of([
        Filter.by_property("dataset_id").contains_any([str(i) for i in datasets]),
        Filter.by_property("document_enabled").equal(True),
        Filter.by_property("segment_enabled").equal(True),
    ])
    hits = service.vector_database_service.collection.query.bm25(
        query=query, query_properties=["text"], filters=allowed, limit=limit)
    lexical = [Document(page_content=h.properties["text"],
                        metadata={key: val for key, val in h.properties.items() if key != "text"})
               for h in hits.objects if h.properties.get("segment_id") and h.properties.get("text")]
    candidates = service._filter_active_documents(fuse([dense, lexical]), datasets)
    if encoder and candidates:
        scores = local_encoder(encoder).predict([(query, d.page_content) for d in candidates])
        candidates = [d for _, d in sorted(zip(scores, candidates), key=lambda item: -float(item[0]))]
    return [Document(page_content=compress(d.page_content, query, 1400), metadata=d.metadata)
            for d in candidates[:k]]

