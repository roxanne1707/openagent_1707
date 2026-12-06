from dataclasses import dataclass
import os
from functools import lru_cache
import tiktoken
from injector import inject
from langchain_classic.embeddings import CacheBackedEmbeddings
from langchain_community.storage import RedisStore
from langchain_core.embeddings import Embeddings
from langchain_openai import OpenAIEmbeddings
from redis import Redis


class LocalMiniLMEmbeddings(Embeddings):
    @staticmethod
    @lru_cache(maxsize=1)
    def encoder(directory):
        from internal.core.research.local_models import LocalEncoder
        return LocalEncoder(directory)

    def __init__(self, directory):
        self.directory = directory

    def embed_documents(self, texts):
        model = self.encoder(self.directory)
        return [vector.tolist() for i in range(0, len(texts), 24)
                for vector in model.embed(texts[i:i + 24])]

    def embed_query(self, text):
        return self.embed_documents([text])[0]


@inject
@dataclass
class EmbeddingsService:
    """文本嵌入模型服务"""
    EMBEDDING_DIMENSION = 1536
    _store: RedisStore
    _embeddings: Embeddings
    _cache_backed_embeddings: CacheBackedEmbeddings

    def __init__(self, redis: Redis):
        """构造函数，初始化文本嵌入模型客户端、存储器、缓存客户端"""
        self._store = RedisStore(client=redis)
        directory = os.getenv("OPENAGENT_MINILM_DIR")
        self._embeddings = LocalMiniLMEmbeddings(directory) if directory else OpenAIEmbeddings(model="text-embedding-3-small")
        self._cache_backed_embeddings = CacheBackedEmbeddings.from_bytes_store(
            self._embeddings,
            self._store,
            namespace="all-minilm-l6-v2" if directory else "embeddings",
            key_encoder="sha256",
        )

    @classmethod
    def calculate_token_count(cls, query: str) -> int:
        """计算传入文本的token数"""
        encoding = tiktoken.encoding_for_model("gpt-3.5")
        return len(encoding.encode(query))

    @property
    def embeddings(self) -> Embeddings:
        return self._embeddings

    @property
    def cache_backed_embeddings(self) -> CacheBackedEmbeddings:
        return self._cache_backed_embeddings

    @property
    def embedding_dimension(self) -> int:
        return 384 if isinstance(self._embeddings, LocalMiniLMEmbeddings) else self.EMBEDDING_DIMENSION
