
from gateway.providers import PROVIDERS, PRICES
from gateway.resilience import breaker_allows


async def order_providers(policy: str, chaos_provider: str | None = None):
    # Rank real providers first. Mock must never win because its price is zero.
    real_providers = ["groq", "gemini"]

    if policy == "best_quality":
        real_providers.sort(
            key=lambda name: PRICES[name]["quality"],
            reverse=True
        )
    elif policy == "fastest":
        # Keep the existing preferred order for fastest routing.
        pass
    else:
        # Default / cheapest policy.
        real_providers.sort(
            key=lambda name: PRICES[name]["input"] + PRICES[name]["output"]
        )

    # Mock is strictly a last-resort fallback.
    names = real_providers + ["mock"]

    # Simulate a provider failure when requested by the chaos header.
    if chaos_provider in names:
        names.remove(chaos_provider)

    allowed = []
    for name in names:
        if await breaker_allows(name):
            allowed.append(name)

    return allowed
