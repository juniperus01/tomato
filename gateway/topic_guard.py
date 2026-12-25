"""Optional embedding-based blocked-topic check over already-redacted text."""

import math

from gateway.semantic_cache import embed
from shared.config import settings

_topic_vectors: dict[str, list[float]] = {}


async def semantic_blocked(text: str, topics: list[str]) -> str | None:
    if not text or not topics:
        return None
    request_vector = await embed(text)
    if not request_vector:
        return None
    for topic in topics:
        topic_key = topic.strip().lower()
        if not topic_key:
            continue
        vector = _topic_vectors.get(topic_key)
        if vector is None:
            vector = await embed(topic_key)
            if vector:
                _topic_vectors[topic_key] = vector
        if not vector or len(vector) != len(request_vector):
            continue
        dot = sum(a * b for a, b in zip(request_vector, vector))
        norm_a = math.sqrt(sum(a * a for a in request_vector))
        norm_b = math.sqrt(sum(b * b for b in vector))
        similarity = dot / (norm_a * norm_b) if norm_a and norm_b else 0
        if similarity >= settings.blocked_topic_similarity_threshold:
            return topic
    return None
