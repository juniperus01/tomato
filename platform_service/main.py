import secrets
from fastapi import FastAPI, Depends, Header, HTTPException
from sqlalchemy.orm import Session
from sqlalchemy import select, func
from shared.db import Base, engine, get_db
from shared.models import Team, APIKey, Trace, Prompt, PromptVersion
from shared.security import issue_key, hash_key
from shared.config import settings

app=FastAPI(title='Tomato Platform Control Plane')
Base.metadata.create_all(bind=engine)

def admin(auth):
    if auth != f'Bearer {settings.admin_token}': raise HTTPException(401,'Admin token required')

@app.get('/health')
def health(): return {'status':'ok','service':'platform'}

@app.post('/api/eval/team')
def create_eval_team(payload:dict, db:Session=Depends(get_db)):
    if not settings.enable_eval_hooks: raise HTTPException(404,'Not found')
    name='eval-'+secrets.token_hex(5)
    team=Team(name=name,rpm=int(payload.get('rpm',60)),budget_inr=float(payload.get('budget_inr',100)),blocked_topics=payload.get('blocked_topics',[]),policy='cheapest')
    db.add(team); db.flush(); key=issue_key(); db.add(APIKey(team_id=team.id,key_hash=hash_key(key),label='evaluation')); db.commit()
    return {'api_key':key}

@app.get('/api/eval/providers')
def eval_providers():
    if not settings.enable_eval_hooks: raise HTTPException(404,'Not found')
    return {'providers':['groq','gemini','mock']}

@app.post('/api/teams')
def create_team(payload:dict, authorization:str|None=Header(default=None), db:Session=Depends(get_db)):
    admin(authorization)
    team=Team(name=payload['name'],rpm=payload.get('rpm',60),budget_inr=payload.get('budget_inr',100),token_budget=payload.get('token_budget',100000),blocked_topics=payload.get('blocked_topics',[]),policy=payload.get('policy','cheapest'))
    db.add(team); db.flush(); key=issue_key(); db.add(APIKey(team_id=team.id,key_hash=hash_key(key))); db.commit()
    return {'team_id':team.id,'api_key':key}

@app.get('/api/teams')
def list_teams(authorization:str|None=Header(default=None),db:Session=Depends(get_db)):
    admin(authorization)
    return [{'id':t.id,'name':t.name,'rpm':t.rpm,'budget_inr':t.budget_inr,'spent_inr':t.spent_inr,'tokens_used':t.tokens_used,'policy':t.policy} for t in db.scalars(select(Team)).all()]

@app.patch('/api/teams/{team_id}')
def update_team(team_id:int,payload:dict,authorization:str|None=Header(default=None),db:Session=Depends(get_db)):
    admin(authorization); team=db.get(Team,team_id)
    if not team: raise HTTPException(404,'Team not found')
    for field in ('rpm','budget_inr','token_budget','blocked_topics','policy'):
        if field in payload: setattr(team,field,payload[field])
    db.commit(); return {'ok':True}

@app.post('/api/prompts')
def create_prompt(payload:dict,authorization:str|None=Header(default=None),db:Session=Depends(get_db)):
    admin(authorization)
    prompt=db.scalar(select(Prompt).where(Prompt.name==payload['name']))
    if not prompt:
        prompt=Prompt(name=payload['name'],production_version=1); db.add(prompt); db.flush()
    next_version=(db.scalar(select(func.max(PromptVersion.version)).where(PromptVersion.prompt_id==prompt.id)) or 0)+1
    version=PromptVersion(prompt_id=prompt.id,version=next_version,template=payload['template']); db.add(version); db.commit()
    return {'prompt':prompt.name,'version':next_version}

@app.post('/api/prompts/{name}/promote/{version}')
def promote(name:str,version:int,authorization:str|None=Header(default=None),db:Session=Depends(get_db)):
    admin(authorization); prompt=db.scalar(select(Prompt).where(Prompt.name==name))
    if not prompt or not db.scalar(select(PromptVersion).where(PromptVersion.prompt_id==prompt.id,PromptVersion.version==version)): raise HTTPException(404,'Prompt version not found')
    prompt.production_version=version; db.commit(); return {'promoted':version}

@app.get('/api/dashboard')
def dashboard(authorization:str|None=Header(default=None),db:Session=Depends(get_db)):
    admin(authorization)
    traces=db.scalars(select(Trace).order_by(Trace.created_at.desc()).limit(1000)).all()
    lat=sorted(t.latency_ms for t in traces); n=len(lat)
    pct=lambda p: lat[min(n-1,int((n-1)*p))] if n else 0
    teams=db.scalars(select(Team)).all()
    return {'requests':n,'p50_ms':pct(.50),'p95_ms':pct(.95),'error_rate':sum(t.error for t in traces)/n if n else 0,'cache_hit_rate':sum(t.cache_hit for t in traces)/n if n else 0,'spend_by_team':{t.name:round(t.spent_inr,6) for t in teams},'recent_traces':[{'team_id':t.team_id,'provider':t.provider,'route':t.route,'latency_ms':t.latency_ms,'cost_inr':t.cost_inr,'fallback':t.fallback,'cache_hit':t.cache_hit} for t in traces[:30]]}
