from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, DeclarativeBase
from shared.config import settings

engine = create_engine(settings.database_url, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

class Base(DeclarativeBase):
    pass

# pgvector is optional for local startup; semantic cache gracefully disables if unavailable.
try:
    with engine.begin() as conn:
        conn.exec_driver_sql('CREATE EXTENSION IF NOT EXISTS vector')
        conn.exec_driver_sql('CREATE TABLE IF NOT EXISTS semantic_cache (id BIGSERIAL PRIMARY KEY, team_id INTEGER NOT NULL, scope_hash VARCHAR(64) NOT NULL, content_hash VARCHAR(64) NOT NULL, answer TEXT NOT NULL, provider VARCHAR(40) NOT NULL, expires_at TIMESTAMP NOT NULL, embedding vector(768) NOT NULL)')
        conn.exec_driver_sql('CREATE INDEX IF NOT EXISTS ix_semantic_cache_team_scope ON semantic_cache(team_id, scope_hash)')
except Exception:
    pass

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
