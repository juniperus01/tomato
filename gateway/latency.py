"""Small Redis-backed rolling provider latency window for routing."""

import time
import uuid

from shared.redis_client import client

WINDOW_SECONDS = 10 * 60
MAX_SAMPLES = 200


def record(provider: str, latency_ms: float) -> None:
    """Record one successful provider response; metrics are best effort."""
    r = client()
    if not r:
        return
    key = f"provider-latency:{provider}"
    now = time.time()
    try:
        pipe = r.pipeline()
        member = f"{float(latency_ms):.6f}:{uuid.uuid4().hex}"
        pipe.zadd(key, {member: now})
        pipe.zremrangebyscore(key, 0, now - WINDOW_SECONDS)
        pipe.zremrangebyrank(key, 0, -MAX_SAMPLES - 1)
        pipe.expire(key, WINDOW_SECONDS * 2)
        pipe.execute()
    except Exception:
        # A routing metric must never make the request fail.
        return


def p50(provider: str) -> float | None:
    """Return the recent median in milliseconds, or None with <5 samples."""
    r = client()
    if not r:
        return None
    key = f"provider-latency:{provider}"
    now = time.time()
    try:
        r.zremrangebyscore(key, 0, now - WINDOW_SECONDS)
        count = r.zcard(key)
        if count < 5:
            return None
        values = r.zrange(key, 0, -1)
        latencies = sorted(float(member.decode().split(':', 1)[0] if isinstance(member, bytes) else member.split(':', 1)[0]) for member in values)
        middle = len(latencies) // 2
        if len(latencies) % 2:
            return latencies[middle]
        return (latencies[middle - 1] + latencies[middle]) / 2
    except Exception:
        return None
