from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file='.env', extra='ignore')
    app_env: str = 'development'
    database_url: str = 'sqlite:///./tomato.db'
    redis_url: str = 'redis://localhost:6379/0'
    groq_api_key: str = ''
    gemini_api_key: str = ''
    groq_model: str = 'llama-3.3-70b-versatile'
    gemini_model: str = 'gemini-2.0-flash'
    gateway_url: str = 'http://localhost:8000'
    platform_url: str = 'http://localhost:8001'
    admin_token: str = 'change-me'
    enable_eval_hooks: bool = False
    cache_ttl_seconds: int = 300
    cache_similarity_threshold: float = 0.92
    blocked_topic_similarity_threshold: float = 0.76
    max_retries: int = 2
    breaker_failures: int = 3
    breaker_cooldown_seconds: int = 30
    run_inline_workers: bool = False
    refund_approval_wait_seconds: int = 600
    refund_approval_poll_seconds: int = 2

settings = Settings()


def validate_production_config(service: str, *, require_providers: bool = False,
                               require_redis: bool = True,
                               require_admin: bool = False,
                               require_mcp: bool = False) -> None:
    if settings.app_env.lower() != 'production':
        return
    if (not settings.database_url or 'localhost' in settings.database_url
            or settings.database_url.startswith('sqlite')):
        raise RuntimeError('Production requires a reachable DATABASE_URL')
    if require_redis and ('localhost' in settings.redis_url or not settings.redis_url):
        raise RuntimeError('Production requires a reachable REDIS_URL')
    if require_providers and (not settings.groq_api_key or not settings.gemini_api_key):
        raise RuntimeError('Production gateway requires GROQ_API_KEY and GEMINI_API_KEY')
    if require_admin and settings.admin_token in ('', 'change-me'):
        raise RuntimeError('Production control plane requires a unique ADMIN_TOKEN')
    if require_mcp and not __import__('os').getenv('MCP_TOKEN'):
        raise RuntimeError('Production MCP service requires MCP_TOKEN')
