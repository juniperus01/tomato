"""pgvector semantic cache. Team + request-scope filters are mandatory."""
import hashlib, json, re
from datetime import datetime, timedelta
import httpx
from sqlalchemy import text
from shared.config import settings
from shared.db import engine


def scope_and_text(team_id:int, payload:dict):
    messages=payload.get('messages',[])
    content=' '.join(str(m.get('content','')) for m in messages if isinstance(m,dict))
    # IDs and numeric literals are exact-match constraints to avoid order/account mix-ups.
    identifiers=re.findall(r'\b[A-Za-z]*[-_]?[A-Za-z]*\d+[A-Za-z0-9_-]*\b|\b\d+(?:\.\d+)?\b',content)
    scope={k:v for k,v in payload.items() if k not in ('messages','stream')}
    scope['identifiers']=identifiers
    raw=json.dumps({'team':team_id,'scope':scope},sort_keys=True,default=str)
    return hashlib.sha256(raw.encode()).hexdigest(),content

async def embed(text_value:str):
    if not settings.gemini_api_key: return None
    url=f'https://generativelanguage.googleapis.com/v1beta/models/gemini-embedding-001:embedContent?key={settings.gemini_api_key}'
    body={'model':'models/gemini-embedding-001','content':{'parts':[{'text':text_value[:8000]}]},'outputDimensionality':768}
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response=await client.post(url,json=body); response.raise_for_status()
            return response.json()['embedding']['values']
    except Exception: return None

async def find(team_id,payload,threshold=None):
    scope,content=scope_and_text(team_id,payload); vector=await embed(content)
    if not vector: return None
    threshold=threshold if threshold is not None else settings.cache_similarity_threshold
    q='['+','.join(map(str,vector))+']'
    sql=text('''SELECT answer, provider, 1-(embedding <=> CAST(:v AS vector)) AS similarity
      FROM semantic_cache WHERE team_id=:team AND scope_hash=:scope AND expires_at>NOW()
      ORDER BY embedding <=> CAST(:v AS vector) LIMIT 1''')
    try:
        with engine.begin() as conn: row=conn.execute(sql,{'v':q,'team':team_id,'scope':scope}).mappings().first()
        return dict(row) if row and float(row['similarity'])>=threshold else None
    except Exception: return None

async def save(team_id,payload,answer,provider):
    scope,content=scope_and_text(team_id,payload); vector=await embed(content)
    if not vector: return
    q='['+','.join(map(str,vector))+']'
    sql=text('''INSERT INTO semantic_cache(team_id,scope_hash,content_hash,answer,provider,expires_at,embedding)
      VALUES(:team,:scope,:content,:answer,:provider,:expires,CAST(:v AS vector))''')
    try:
        with engine.begin() as conn:
            conn.execute(sql,{'team':team_id,'scope':scope,'content':hashlib.sha256(content.encode()).hexdigest(),'answer':answer,'provider':provider,'expires':datetime.utcnow()+timedelta(seconds=settings.cache_ttl_seconds),'v':q})
    except Exception: pass
