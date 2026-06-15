"""
app/services/rag_service.py
"""
import logging, time, uuid
from typing import Optional
from qdrant_client import AsyncQdrantClient
from qdrant_client.models import (
    Distance, PointStruct, VectorParams,
    Filter, FieldCondition, MatchValue
)
from app.core.config import settings

logger = logging.getLogger(__name__)


class RAGService:
    def __init__(self):
        self._client: Optional[AsyncQdrantClient] = None
        self._embed_model = None
        self._ready = False

    def _client_(self) -> AsyncQdrantClient:
        if not self._client:
            self._client = AsyncQdrantClient(
                host=settings.QDRANT_HOST, port=settings.QDRANT_PORT,
                api_key=settings.QDRANT_API_KEY,
            )
        return self._client

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not self._embed_model:
            from fastembed import TextEmbedding
            logger.info(f"Loading {settings.EMBEDDING_MODEL}")
            self._embed_model = TextEmbedding(model_name=settings.EMBEDDING_MODEL, max_length=512)
        return [e.tolist() for e in self._embed_model.embed(texts)]

    async def ensure_collection(self):
        if self._ready: return
        client = self._client_()
        colls = await client.get_collections()
        names = [c.name for c in colls.collections]
        if settings.QDRANT_COLLECTION not in names:
            await client.create_collection(
                collection_name=settings.QDRANT_COLLECTION,
                vectors_config=VectorParams(size=settings.EMBEDDING_DIM, distance=Distance.COSINE),
            )
            for field in ["tenant_id", "agent_id", "source_id"]:
                await client.create_payload_index(
                    collection_name=settings.QDRANT_COLLECTION,
                    field_name=field, field_schema="keyword",
                )
            logger.info(f"Created Qdrant collection: {settings.QDRANT_COLLECTION}")
        self._ready = True

    async def index(self, tenant_id: str, agent_id: Optional[str], source_id: str, chunks: list[dict]) -> int:
        await self.ensure_collection()
        if not chunks: return 0
        embeddings = self.embed([c["text"] for c in chunks])
        points = [
            PointStruct(
                id=str(uuid.uuid4()),
                vector=emb,
                payload={
                    "tenant_id": tenant_id, "agent_id": agent_id or "",
                    "source_id": source_id, "text": c["text"],
                    "source_url": c.get("source_url", ""), "source_type": c.get("source_type", ""),
                }
            )
            for c, emb in zip(chunks, embeddings)
        ]
        for i in range(0, len(points), 100):
            await self._client_().upsert(collection_name=settings.QDRANT_COLLECTION, points=points[i:i+100])
        return len(points)

    async def search(self, query: str, tenant_id: str, agent_id: Optional[str] = None, top_k: int = 5, threshold: float = 0.3) -> list[dict]:
        await self.ensure_collection()
        emb = self.embed([query])[0]
        must = [FieldCondition(key="tenant_id", match=MatchValue(value=tenant_id))]
        if agent_id:
            must.append(FieldCondition(key="agent_id", match=MatchValue(value=agent_id)))
        results = await self._client_().search(
            collection_name=settings.QDRANT_COLLECTION,
            query_vector=emb,
            query_filter=Filter(must=must),
            limit=top_k, score_threshold=threshold, with_payload=True,
        )
        return [{"text": r.payload["text"], "source_url": r.payload.get("source_url",""), "score": r.score} for r in results]

    async def search_as_context(self, query: str, tenant_id: str, agent_id: Optional[str] = None, max_chars: int = 2000) -> str:
        results = await self.search(query, tenant_id, agent_id)
        parts, total = [], 0
        for r in results:
            if total + len(r["text"]) > max_chars: break
            parts.append(r["text"]); total += len(r["text"])
        return "\n\n".join(parts)

    async def delete_source(self, source_id: str, tenant_id: str):
        await self.ensure_collection()
        await self._client_().delete(
            collection_name=settings.QDRANT_COLLECTION,
            points_selector=Filter(must=[
                FieldCondition(key="tenant_id", match=MatchValue(value=tenant_id)),
                FieldCondition(key="source_id", match=MatchValue(value=source_id)),
            ]),
        )

    async def delete_tenant(self, tenant_id: str):
        await self.ensure_collection()
        await self._client_().delete(
            collection_name=settings.QDRANT_COLLECTION,
            points_selector=Filter(must=[FieldCondition(key="tenant_id", match=MatchValue(value=tenant_id))]),
        )


_rag: Optional[RAGService] = None
def get_rag() -> RAGService:
    global _rag
    if not _rag: _rag = RAGService()
    return _rag
