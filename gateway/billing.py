import json, math
from fastapi import HTTPException
from shared.redis_client import client
from shared.config import settings
from gateway.providers import PRICES

# Redis Lua makes the reservation atomic across gateway instances.
RESERVE = """
local used=tonumber(redis.call('GET',KEYS[1]) or '0')
local limit=tonumber(ARGV[1])
local amount=tonumber(ARGV[2])
if used+amount>limit then return 0 end
redis.call('INCRBYFLOAT',KEYS[1],amount); redis.call('EXPIRE',KEYS[1],86400); return 1
"""

def check_rpm(team_id, rpm):
    r=client()
    if not r:
        if settings.app_env.lower()=='production': raise HTTPException(503,{'error':{'message':'Rate-limit backend unavailable','type':'service_unavailable'}})
        return
    key=f'rpm:{team_id}:{__import__("time").time_ns()//60_000_000_000}'
    try: n=r.incr(key); r.expire(key,70)
    except Exception as exc: raise HTTPException(503,{'error':{'message':'Rate-limit backend unavailable','type':'service_unavailable'}}) from exc
    if n>rpm: raise HTTPException(429, {'error':{'message':'requests_per_minute limit exceeded','type':'rate_limit_error'}}, headers={'Retry-After':'60'})

def estimate_request(payload):
    messages = payload.get('messages', [])
    input_tokens = max(1, math.ceil(len(json.dumps(messages, ensure_ascii=False, default=str)) / 4))
    output_limit = payload.get('max_completion_tokens', payload.get('max_tokens', 4096))
    try: output_tokens = max(1, int(output_limit))
    except (TypeError, ValueError): output_tokens = 4096
    max_input_rate = max(PRICES[name]['input'] for name in ('groq','gemini'))
    max_output_rate = max(PRICES[name]['output'] for name in ('groq','gemini'))
    estimated_tokens = input_tokens + output_tokens
    estimated_inr = (input_tokens * max_input_rate + output_tokens * max_output_rate) / 1000
    return estimated_inr, estimated_tokens


def reserve(team, estimated_inr=0.02, estimated_tokens=1000):
    r=client()
    if not r and settings.app_env.lower()=='production':
        raise HTTPException(503,{'error':{'message':'Budget backend unavailable','type':'service_unavailable'}})
    if r:
        script="""
        local money=tonumber(redis.call('GET',KEYS[1]) or '0')
        local tokens=tonumber(redis.call('GET',KEYS[2]) or '0')
        if money+tonumber(ARGV[1])>tonumber(ARGV[2]) then return -1 end
        if tokens+tonumber(ARGV[3])>tonumber(ARGV[4]) then return -2 end
        redis.call('INCRBYFLOAT',KEYS[1],ARGV[1]); redis.call('INCRBY',KEYS[2],ARGV[3])
        redis.call('EXPIRE',KEYS[1],86400); redis.call('EXPIRE',KEYS[2],86400); return 1
        """
        try: result=r.eval(script,2,f'budget:{team.id}',f'tokens:{team.id}',estimated_inr,team.budget_inr,estimated_tokens,team.token_budget)
        except Exception as exc: raise HTTPException(503,{'error':{'message':'Budget backend unavailable','type':'service_unavailable'}}) from exc
        if result==-1: raise HTTPException(429, {'error':{'message':'INR budget exceeded','type':'budget_exceeded'}})
        if result==-2: raise HTTPException(429, {'error':{'message':'Token budget exceeded','type':'token_budget_exceeded'}})
    elif team.spent_inr+estimated_inr>team.budget_inr:
        raise HTTPException(429, {'error':{'message':'INR budget exceeded','type':'budget_exceeded'}})
    elif team.tokens_used+estimated_tokens>team.token_budget:
        raise HTTPException(429, {'error':{'message':'Token budget exceeded','type':'token_budget_exceeded'}})

def reconcile_reservation(team_id, actual_inr, actual_tokens, reserved_inr=0.02, reserved_tokens=1000):
    r=client()
    if r:
        r.incrbyfloat(f'budget:{team_id}', actual_inr-reserved_inr)
        r.incrby(f'tokens:{team_id}', actual_tokens-reserved_tokens)

def cost(provider, inp, out):
    p=PRICES[provider]
    # PRICES are INR per 1K tokens.
    return (inp*p['input'] + out*p['output']) / 1000
