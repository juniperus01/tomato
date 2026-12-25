import hashlib, secrets
from sqlalchemy import select
from fastapi import HTTPException
from shared.models import APIKey

def issue_key() -> str:
    return 'tmt_' + secrets.token_urlsafe(32)

def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()

def authenticate(db, authorization: str | None):
    if not authorization or not authorization.startswith('Bearer '):
        raise HTTPException(401, 'Missing bearer API key')
    digest = hash_key(authorization[7:].strip())
    row = db.scalar(select(APIKey).where(APIKey.key_hash == digest, APIKey.active.is_(True)))
    if not row:
        raise HTTPException(401, 'Invalid API key')
    return row.team_id
