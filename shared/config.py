from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file='.env', extra='ignore')
    app_env: str = 'development'
    database_url: str = 'postgresql+psycopg://tomato:tomato@localhost:5432/tomato'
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
    max_retries: int = 2
    breaker_failures: int = 3
    breaker_cooldown_seconds: int = 30

settings = Settings()
