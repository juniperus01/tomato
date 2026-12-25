import pytest

from gateway import resilience
from gateway.providers import ProviderFailure


class FailsProvider:
    name = 'unit'
    def __init__(self, error):
        self.error = error
        self.calls = 0
    async def create(self, _payload):
        self.calls += 1
        raise self.error


@pytest.mark.asyncio
async def test_non_transient_provider_4xx_is_not_retried(monkeypatch):
    monkeypatch.setattr(resilience.settings, 'max_retries', 2)
    provider = FailsProvider(ProviderFailure('unit', 'bad request', status_code=400))
    with pytest.raises(ProviderFailure):
        await resilience.call_with_retry(provider, {})
    assert provider.calls == 1


@pytest.mark.asyncio
async def test_transient_5xx_uses_configured_retry_count(monkeypatch):
    monkeypatch.setattr(resilience.settings, 'max_retries', 2)
    async def no_sleep(_delay):
        return None
    monkeypatch.setattr(resilience.asyncio, 'sleep', no_sleep)
    provider = FailsProvider(ProviderFailure('unit', 'unavailable', status_code=503, retryable=True))
    monkeypatch.setattr(resilience, 'breaker_failure', lambda _provider: None)
    with pytest.raises(ProviderFailure):
        await resilience.call_with_retry(provider, {})
    assert provider.calls == 3
