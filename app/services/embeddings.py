import hashlib
import json
import math
import redis
from openai import OpenAI
from app.core.config import settings

redis_sync = redis.Redis.from_url(settings.REDIS_URL, decode_responses=True)
_openai = OpenAI(
    api_key=settings.OPENAI_API_KEY,
    base_url=settings.OPENAI_BASE_URL or None,
)


def _l2_normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vec))
    return [x / norm for x in vec] if norm > 0 else vec


def embed_texts(texts: list[str]) -> list[list[float]]:
    if not texts:
        return []
    resp = _openai.embeddings.create(
        model=settings.EMBEDDING_MODEL,
        input=texts,
        dimensions=settings.EMBEDDING_DIM,
    )
    return [_l2_normalize(item.embedding) for item in resp.data]


def embed_query_cached(query: str) -> list[float]:
    key = f"emb:{settings.EMBEDDING_MODEL}:{settings.EMBEDDING_DIM}:{hashlib.sha256(query.encode()).hexdigest()}"
    cached = redis_sync.get(key)
    if cached:
        return json.loads(cached)
    vec = embed_texts([query])[0]
    redis_sync.setex(key, 86400, json.dumps(vec))
    return vec