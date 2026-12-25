
import time
import random
import asyncio

from shared.redis_client import client
from shared.config import settings
from gateway.providers import ProviderFailure


# Quota exhaustion should not trigger another request
# until the quota window is expected to recover.
QUOTA_COOLDOWN_SECONDS = 24 * 60 * 60


def counts_as_breaker_failure(exc):
    if isinstance(exc, ProviderFailure):
        return exc.quota_exhausted or exc.status_code == 429 or (
            isinstance(exc.status_code, int) and exc.status_code >= 500
        ) or exc.retryable
    return isinstance(exc, (asyncio.TimeoutError, TimeoutError))


async def breaker_allows(provider: str) -> bool:
    r = client()

    if not r:
        return True

    try:
        key = f'breaker:{provider}'
        state = r.hgetall(key)

        if state.get('state') != 'open':
            return True

    # Quota-exhausted providers remain disabled
    # until their quota cooldown expires.
        quota_until = float(state.get('quota_until', 0))

        if quota_until and time.time() < quota_until:
            return False

        if quota_until:
            r.hdel(key, 'quota_until')

    # Normal circuit-breaker cooldown.
        if time.time() - float(state.get('opened_at', 0)) >= settings.breaker_cooldown_seconds:
            return bool(r.set(f'breaker-probe:{provider}', '1', nx=True,
                              ex=settings.breaker_cooldown_seconds))
        return False
    except Exception:
        return True


def breaker_success(provider: str):
    r = client()

    if r:
        try:
            r.delete(f'breaker:{provider}', f'breaker:{provider}:failures', f'breaker-probe:{provider}')
        except Exception: pass


def breaker_failure(provider: str):
    r = client()

    if not r:
        return

    key = f'breaker:{provider}'

    try:
        count = r.incr(key + ':failures')
        r.expire(key + ':failures', 120)
    except Exception: return

    if count >= settings.breaker_failures:
        try: r.hset(key, mapping={'state':'open','opened_at':str(time.time())})
        except Exception: pass


def breaker_quota_exhausted(provider: str):
    r = client()

    if not r:
        return

    now = time.time()

    try:
        r.hset(f'breaker:{provider}', mapping={'state':'open','opened_at':str(now),'quota_until':str(now + QUOTA_COOLDOWN_SECONDS)})
        r.delete(f'breaker-probe:{provider}')
    except Exception: return

    print(
        f'[Tomato] {provider} quota exhausted. '
        f'Provider disabled for 24 hours.'
    )


async def call_with_retry(provider, payload):
    last = None

    for attempt in range(settings.max_retries + 1):

        try:
            result = await asyncio.wait_for(
                provider.create(payload),
                timeout=45
            )

            breaker_success(provider.name)

            return result

        except Exception as exc:
            last = exc

            # Permanent quota exhaustion:
            # open the circuit immediately and do not retry.
            if (
                isinstance(exc, ProviderFailure)
                and exc.quota_exhausted
            ):
                breaker_quota_exhausted(provider.name)
                raise

            retryable = (exc.retryable if isinstance(exc, ProviderFailure)
                         else isinstance(exc, (asyncio.TimeoutError, TimeoutError)))
            if not retryable or attempt >= settings.max_retries:
                break
            await asyncio.sleep(_retry_delay(exc, attempt))

    # Count transient/provider failures once, not client-side 4xx errors.
    if counts_as_breaker_failure(last):
        breaker_failure(provider.name)

    raise last


def _retry_delay(exc, attempt):
    headers = getattr(getattr(exc, 'response', None), 'headers', {}) or {}
    retry_after = getattr(exc, 'retry_after', None)
    if retry_after is None and hasattr(headers, 'get'):
        retry_after = headers.get('retry-after')
    try:
        if retry_after is not None:
            return min(max(float(retry_after), 0), 10)
    except (TypeError, ValueError):
        pass
    return min(2 ** attempt + random.random() * 0.2, 4)


async def stream_with_retry(provider, payload):
    """Retry transient stream setup failures, never replay after first chunk."""
    for attempt in range(settings.max_retries + 1):
        started = False
        try:
            async for chunk in provider.stream(payload):
                started = True
                yield chunk
            return
        except Exception as exc:
            retryable = (exc.retryable if isinstance(exc, ProviderFailure)
                         else isinstance(exc, (asyncio.TimeoutError, TimeoutError)))
            if started or not retryable or attempt >= settings.max_retries:
                raise
            if isinstance(exc, ProviderFailure) and exc.quota_exhausted:
                raise
            await asyncio.sleep(_retry_delay(exc, attempt))
