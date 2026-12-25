
import time
import random
import asyncio

from shared.redis_client import client
from shared.config import settings
from gateway.providers import ProviderFailure


# Quota exhaustion should not trigger another request
# until the quota window is expected to recover.
QUOTA_COOLDOWN_SECONDS = 24 * 60 * 60


async def breaker_allows(provider: str) -> bool:
    r = client()

    if not r:
        return True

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
    if (
        time.time() - float(state.get('opened_at', 0))
        >= settings.breaker_cooldown_seconds
    ):
        return bool(
            r.set(
                f'breaker-probe:{provider}',
                '1',
                nx=True,
                ex=settings.breaker_cooldown_seconds
            )
        )

    return False


def breaker_success(provider: str):
    r = client()

    if r:
        r.delete(
            f'breaker:{provider}',
            f'breaker:{provider}:failures',
            f'breaker-probe:{provider}'
        )


def breaker_failure(provider: str):
    r = client()

    if not r:
        return

    key = f'breaker:{provider}'

    count = r.incr(key + ':failures')
    r.expire(key + ':failures', 120)

    if count >= settings.breaker_failures:
        r.hset(
            key,
            mapping={
                'state': 'open',
                'opened_at': str(time.time())
            }
        )


def breaker_quota_exhausted(provider: str):
    r = client()

    if not r:
        return

    now = time.time()

    r.hset(
        f'breaker:{provider}',
        mapping={
            'state': 'open',
            'opened_at': str(now),
            'quota_until': str(
                now + QUOTA_COOLDOWN_SECONDS
            )
        }
    )

    r.delete(f'breaker-probe:{provider}')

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

            # Retry other failures with exponential backoff.
            if attempt < settings.max_retries:
                await asyncio.sleep(
                    min(
                        2 ** attempt + random.random() * 0.2,
                        4
                    )
                )

    # Count the final failure once, not once per retry.
    breaker_failure(provider.name)

    raise last
