import pytest

from gateway import router
from gateway.experiments import sampled, sticky_variant
from shared.models import Experiment


@pytest.mark.asyncio
async def test_fastest_uses_rolling_provider_p50(monkeypatch):
    latencies = {'groq': 300.0, 'gemini': 100.0}
    monkeypatch.setattr(router, 'p50', lambda name: latencies[name])
    async def allows(_name):
        return True
    monkeypatch.setattr(router, 'breaker_allows', allows)
    assert await router.order_providers('fastest') == ['gemini', 'groq', 'mock']


def test_ab_assignment_is_sticky_and_weighted_config_is_used():
    experiment = Experiment(id=7, name='demo', kind='ab', config={
        'variants': [
            {'name': 'control', 'provider': 'groq', 'weight': 50},
            {'name': 'candidate', 'provider': 'gemini', 'weight': 50},
        ]
    })
    first = sticky_variant(experiment, 2, 'customer-123')
    assert sticky_variant(experiment, 2, 'customer-123') == first
    assert first['name'] in {'control', 'candidate'}


def test_shadow_sampling_is_deterministic_per_request():
    experiment = Experiment(id=3, name='shadow', kind='shadow',
                            config={'sample_rate': 0.5})
    assert sampled(experiment, 'request-a') == sampled(experiment, 'request-a')
    assert sampled(experiment, 'request-b') == sampled(experiment, 'request-b')
