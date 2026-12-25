import redis, threading, time
from shared.config import settings

r = redis.Redis.from_url(
    settings.redis_url,
    decode_responses=True,
    socket_connect_timeout=2,
    health_check_interval=30,
)
_available = False
_last_attempt = 0.0
_lock = threading.Lock()

# Development fallback only. Production deployment must provide Redis.
_memory = {}
def client():
    global _available, _last_attempt
    if _available:
        return r
    now = time.monotonic()
    if now - _last_attempt < 5:
        return None
    with _lock:
        now = time.monotonic()
        if _available:
            return r
        if now - _last_attempt < 5:
            return None
        _last_attempt = now
        try:
            r.ping()
            _available = True
            return r
        except Exception:
            return None
