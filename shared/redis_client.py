import redis
from shared.config import settings

try:
    r = redis.Redis.from_url(settings.redis_url, decode_responses=True, socket_connect_timeout=2)
    r.ping()
except Exception:
    r = None

# Development fallback only. Production deployment must provide Redis.
_memory = {}
def client(): return r
