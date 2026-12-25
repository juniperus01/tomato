import hashlib, json
from shared.redis_client import client
from shared.config import settings

def cache_key(team_id: int, payload: dict) -> str:
    # Exact scope includes messages, parameters, model route, prompt and schema.
    raw=json.dumps({'team':team_id,'payload':payload},sort_keys=True,default=str,separators=(',',':'))
    return 'cache:'+hashlib.sha256(raw.encode()).hexdigest()

def eligible(payload: dict, redaction_map: dict) -> bool:
    return not payload.get('tools') and not payload.get('tool_choice') and not redaction_map

def get(team_id, payload):
    r=client()
    if not r: return None
    try:
        value=r.get(cache_key(team_id,payload))
        return json.loads(value) if value else None
    except Exception: return None

def put(team_id,payload,result):
    r=client()
    if r:
        try: r.setex(cache_key(team_id,payload), settings.cache_ttl_seconds, json.dumps(result,default=str))
        except Exception: return
