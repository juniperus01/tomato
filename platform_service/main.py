import secrets, math
import threading
import httpx
from contextlib import asynccontextmanager
from datetime import datetime
from fastapi import FastAPI, Depends, Header, HTTPException, BackgroundTasks
from sqlalchemy.orm import Session
from sqlalchemy import select, func, case, update, text, create_engine
from fastapi.responses import JSONResponse
from shared.db import create_schema, get_db, engine as database_engine
from shared.redis_client import r as redis_client
from shared.models import (Team, APIKey, Trace, Prompt, PromptVersion,
                           Experiment, ExperimentFeedback, EvalDataset,
                           EvalCase, EvalRun, EvalResult, ShadowResult)
from shared.models import Order, RefundApproval
from shared.security import issue_key, hash_key
from shared.config import settings
from shared.config import validate_production_config

@asynccontextmanager
async def lifespan(_app):
    validate_production_config('platform', require_admin=True)
    if settings.run_inline_workers:
        from workers.trace_worker import run as run_trace_worker
        from workers.shadow_worker import run as run_shadow_worker
        threading.Thread(target=run_trace_worker,name='trace-worker',daemon=True).start()
        threading.Thread(target=run_shadow_worker,name='shadow-worker',daemon=True).start()
    yield


app=FastAPI(title='Tomato Platform Control Plane',lifespan=lifespan)
create_schema()

def admin(auth):
    if auth != f'Bearer {settings.admin_token}': raise HTTPException(401,'Admin token required')

@app.get('/health')
def health(): return {'status':'ok','service':'platform'}

def _probe_gateway():
    response=httpx.get(f"{settings.gateway_url.rstrip('/')}/health",
                       timeout=httpx.Timeout(3.0,connect=2.0))
    result={'http_status':response.status_code}
    if response.is_success:
        result['status']='ok'
    else:
        result.update(status='error',error='Gateway returned a non-success response')
    return result

def _probe_postgres():
    # Use the application's SQLAlchemy URL, with short connection and statement limits.
    connect_args={}
    if database_engine.dialect.name=='postgresql':
        connect_args={'connect_timeout':2,'options':'-c statement_timeout=3000'}
    probe_engine=create_engine(database_engine.url,pool_pre_ping=True,connect_args=connect_args)
    try:
        with probe_engine.connect() as connection:
            connection.execute(text('SELECT 1')).scalar_one()
    finally:
        probe_engine.dispose()
    return {'status':'ok'}

def _probe_redis():
    # Clone the existing configured pool so the probe adds finite socket timeouts
    # without changing the gateway's shared Redis client behavior.
    configured_pool=redis_client.connection_pool
    connection_args=dict(configured_pool.connection_kwargs)
    connection_args.update(socket_connect_timeout=2,socket_timeout=2)
    probe_pool=type(configured_pool)(
        connection_class=configured_pool.connection_class,
        **connection_args,
    )
    probe_client=type(redis_client)(connection_pool=probe_pool)
    try:
        probe_client.ping()
    finally:
        try:
            probe_client.close()
        finally:
            probe_pool.disconnect()
    return {'status':'ok'}

def _safe_probe(name,probe):
    try:
        return probe()
    except httpx.TimeoutException:
        messages={
            'gateway':'Gateway request timed out',
            'postgres':'PostgreSQL check timed out',
            'redis':'Redis PING timed out',
        }
        return {'status':'error','error':messages[name]}
    except httpx.HTTPError:
        messages={
            'gateway':'Gateway connection failed',
            'postgres':'PostgreSQL connection failed',
            'redis':'Redis PING failed',
        }
        return {'status':'error','error':messages[name]}
    except Exception:
        messages={
            'gateway':'Gateway connection failed',
            'postgres':'PostgreSQL connection failed',
            'redis':'Redis PING failed',
        }
        return {'status':'error','error':messages[name]}

@app.get('/api/diagnostics/connectivity')
def connectivity_diagnostic(authorization:str|None=Header(default=None)):
    admin(authorization)
    results={
        'gateway':_safe_probe('gateway',_probe_gateway),
        'postgres':_safe_probe('postgres',_probe_postgres),
        'redis':_safe_probe('redis',_probe_redis),
    }
    status_code=200 if all(result.get('status')=='ok' for result in results.values()) else 503
    return JSONResponse(content=results,status_code=status_code)

@app.post('/api/eval/team')
def create_eval_team(payload:dict, db:Session=Depends(get_db)):
    if not settings.enable_eval_hooks: raise HTTPException(404,'Not found')
    rpm=int(payload.get('rpm',60)); budget=float(payload.get('budget_inr',100)); tokens=int(payload.get('token_budget',100000))
    if rpm<1 or budget<0 or tokens<1: raise HTTPException(400,'rpm and token_budget must be positive; budget must be non-negative')
    topics=payload.get('blocked_topics',[])
    if not isinstance(topics,list) or not all(isinstance(x,str) for x in topics): raise HTTPException(400,'blocked_topics must be an array of strings')
    name='eval-'+secrets.token_hex(5)
    team=Team(name=name,rpm=rpm,budget_inr=budget,token_budget=tokens,blocked_topics=topics,policy='cheapest')
    db.add(team); db.flush(); key=issue_key(); db.add(APIKey(team_id=team.id,key_hash=hash_key(key),label='evaluation')); db.commit()
    return {'api_key':key}

@app.get('/api/eval/providers')
def eval_providers():
    if not settings.enable_eval_hooks: raise HTTPException(404,'Not found')
    return {'providers':['groq','gemini','mock']}

@app.post('/api/teams')
def create_team(payload:dict, authorization:str|None=Header(default=None), db:Session=Depends(get_db)):
    admin(authorization)
    if payload.get('policy','cheapest') not in ('cheapest','fastest','best_quality'):
        raise HTTPException(400,'Unsupported routing policy')
    if int(payload.get('rpm',60)) < 1 or float(payload.get('budget_inr',100)) < 0 or int(payload.get('token_budget',100000)) < 1:
        raise HTTPException(400,'RPM and token budget must be positive; budget must be non-negative')
    team=Team(name=payload['name'],rpm=payload.get('rpm',60),budget_inr=payload.get('budget_inr',100),token_budget=payload.get('token_budget',100000),blocked_topics=payload.get('blocked_topics',[]),policy=payload.get('policy','cheapest'))
    db.add(team); db.flush(); key=issue_key(); db.add(APIKey(team_id=team.id,key_hash=hash_key(key))); db.commit()
    return {'team_id':team.id,'api_key':key}

@app.get('/api/teams')
def list_teams(authorization:str|None=Header(default=None),db:Session=Depends(get_db)):
    admin(authorization)
    return [{'id':t.id,'name':t.name,'rpm':t.rpm,'budget_inr':t.budget_inr,'token_budget':t.token_budget,'spent_inr':t.spent_inr,'tokens_used':t.tokens_used,'blocked_topics':t.blocked_topics or [],'policy':t.policy} for t in db.scalars(select(Team)).all()]

@app.patch('/api/teams/{team_id}')
def update_team(team_id:int,payload:dict,authorization:str|None=Header(default=None),db:Session=Depends(get_db)):
    admin(authorization); team=db.get(Team,team_id)
    if not team: raise HTTPException(404,'Team not found')
    if 'policy' in payload and payload['policy'] not in ('cheapest','fastest','best_quality'): raise HTTPException(400,'Unsupported routing policy')
    if 'rpm' in payload and int(payload['rpm'])<1: raise HTTPException(400,'RPM must be positive')
    if 'token_budget' in payload and int(payload['token_budget'])<1: raise HTTPException(400,'Token budget must be positive')
    if 'budget_inr' in payload and float(payload['budget_inr'])<0: raise HTTPException(400,'Budget must be non-negative')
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

@app.get('/api/prompts')
def list_prompts(authorization:str|None=Header(default=None),db:Session=Depends(get_db)):
    admin(authorization)
    prompts=db.scalars(select(Prompt).order_by(Prompt.name)).all()
    return [{'name':p.name,'production_version':p.production_version,'versions':[v.version for v in db.scalars(select(PromptVersion).where(PromptVersion.prompt_id==p.id).order_by(PromptVersion.version)).all()]} for p in prompts]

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
    return {'requests':n,'p50_ms':pct(.50),'p95_ms':pct(.95),'error_rate':sum(t.error for t in traces)/n if n else 0,'cache_hit_rate':sum(t.cache_hit for t in traces)/n if n else 0,'spend_by_team':{t.name:round(t.spent_inr,6) for t in teams},'recent_traces':[{'request_id':t.request_id,'team_id':t.team_id,'provider':t.provider,'route':t.route,'input_tokens':t.input_tokens,'output_tokens':t.output_tokens,'latency_ms':t.latency_ms,'cost_inr':t.cost_inr,'fallback':t.fallback,'cache_hit':t.cache_hit,'error':t.error} for t in traces[:30]]}


@app.post('/api/teams/{team_id}/keys')
def create_team_key(team_id:int,payload:dict,authorization:str|None=Header(default=None),db:Session=Depends(get_db)):
    admin(authorization)
    if not db.get(Team,team_id): raise HTTPException(404,'Team not found')
    key=issue_key()
    row=APIKey(team_id=team_id,key_hash=hash_key(key),label=payload.get('label','default'))
    db.add(row); db.commit(); db.refresh(row)
    return {'id':row.id,'api_key':key,'label':row.label}


@app.get('/api/teams/{team_id}/keys')
def list_team_keys(team_id:int,authorization:str|None=Header(default=None),db:Session=Depends(get_db)):
    admin(authorization)
    if not db.get(Team,team_id): raise HTTPException(404,'Team not found')
    return [{'id':k.id,'label':k.label,'active':k.active} for k in db.scalars(select(APIKey).where(APIKey.team_id==team_id)).all()]


@app.patch('/api/keys/{key_id}')
def update_key(key_id:int,payload:dict,authorization:str|None=Header(default=None),db:Session=Depends(get_db)):
    admin(authorization); row=db.get(APIKey,key_id)
    if not row: raise HTTPException(404,'API key not found')
    if 'active' in payload: row.active=bool(payload['active'])
    if 'label' in payload: row.label=str(payload['label'])[:120]
    db.commit(); return {'ok':True}


@app.post('/api/eval/datasets')
def create_eval_dataset(payload:dict,authorization:str|None=Header(default=None),db:Session=Depends(get_db)):
    admin(authorization)
    name=str(payload.get('name','')).strip(); cases=payload.get('cases')
    if not name or not isinstance(cases,list) or not cases:
        raise HTTPException(400,'name and a non-empty cases array are required')
    if db.scalar(select(EvalDataset).where(EvalDataset.name==name)):
        raise HTTPException(409,'Dataset already exists')
    dataset=EvalDataset(name=name); db.add(dataset); db.flush()
    for item in cases:
        if not isinstance(item,dict) or not isinstance(item.get('input'),str) or not isinstance(item.get('expected'),str):
            raise HTTPException(400,'Each case requires string input and expected fields')
        db.add(EvalCase(dataset_id=dataset.id,input=item['input'],expected=item['expected']))
    db.commit(); return {'dataset_id':dataset.id,'cases':len(cases)}


@app.get('/api/eval/datasets')
def list_eval_datasets(authorization:str|None=Header(default=None),db:Session=Depends(get_db)):
    admin(authorization)
    return [{'id':d.id,'name':d.name,'cases':db.scalar(select(func.count(EvalCase.id)).where(EvalCase.dataset_id==d.id))} for d in db.scalars(select(EvalDataset).order_by(EvalDataset.id)).all()]


@app.get('/api/eval/runs')
def list_eval_runs(authorization:str|None=Header(default=None),db:Session=Depends(get_db)):
    admin(authorization)
    return [{'id':r.id,'dataset_id':r.dataset_id,'prompt_version':r.prompt_version,'model':r.model,'status':r.status,'metrics':r.metrics,'created_at':r.created_at.isoformat()} for r in db.scalars(select(EvalRun).order_by(EvalRun.created_at.desc())).all()]


@app.post('/api/eval/run')
def start_eval_run(payload:dict,background_tasks:BackgroundTasks,authorization:str|None=Header(default=None)):
    admin(authorization)
    api_key=str(payload.get('api_key','')).strip()
    if not api_key or len(api_key)>512:
        raise HTTPException(400,'A valid team API key is required for the evaluation run')
    # The key is passed only to the background task and is never persisted.
    from workers.eval_runner import run as run_evaluation
    background_tasks.add_task(run_evaluation,api_key)
    return {'status':'queued','detail':'Four prompt-version/model runs are starting in the background.'}


@app.get('/api/eval/runs/{run_id}')
def get_eval_run(run_id:int,authorization:str|None=Header(default=None),db:Session=Depends(get_db)):
    admin(authorization); run=db.get(EvalRun,run_id)
    if not run: raise HTTPException(404,'Eval run not found')
    results=db.scalars(select(EvalResult).where(EvalResult.run_id==run_id)).all()
    return {'id':run.id,'dataset_id':run.dataset_id,'prompt_version':run.prompt_version,'model':run.model,'status':run.status,'metrics':run.metrics,'results':[{'case_id':r.case_id,'predicted':r.predicted,'correct':r.correct,'latency_ms':r.latency_ms,'input_tokens':r.input_tokens,'output_tokens':r.output_tokens,'cost_inr':r.cost_inr,'error':r.error} for r in results]}


@app.post('/api/experiments')
def create_experiment(payload:dict,authorization:str|None=Header(default=None),db:Session=Depends(get_db)):
    admin(authorization)
    name=str(payload.get('name','')).strip(); kind=payload.get('kind'); config=payload.get('config',{})
    if not name or kind not in ('ab','shadow') or not isinstance(config,dict):
        raise HTTPException(400,'name, kind (ab or shadow), and config are required')
    if db.scalar(select(Experiment).where(Experiment.name==name)):
        raise HTTPException(409,'Experiment name already exists')
    team_id=payload.get('team_id')
    if team_id is not None and not db.get(Team,int(team_id)): raise HTTPException(404,'Team not found')
    if kind=='ab':
        variants=config.get('variants')
        if not isinstance(variants,list) or len(variants)!=2: raise HTTPException(400,'A/B config requires exactly two variants')
        seen=set()
        for v in variants:
            try: weight=float(v.get('weight',0)) if isinstance(v,dict) else 0
            except (TypeError,ValueError): weight=0
            if not isinstance(v,dict) or v.get('provider') not in ('groq','gemini','mock') or not v.get('name') or len(str(v.get('name',''))) > 80 or not math.isfinite(weight) or weight<=0 or v.get('name') in seen:
                raise HTTPException(400,'Each variant requires name, supported provider, and positive weight')
            seen.add(v['name'])
            v['weight']=weight
    else:
        if config.get('candidate') not in ('groq','gemini','mock'): raise HTTPException(400,'Shadow config requires a supported candidate')
        try: rate=float(config.get('sample_rate',0))
        except (TypeError,ValueError): rate=-1
        if not math.isfinite(rate) or not 0<=rate<=1: raise HTTPException(400,'sample_rate must be between 0 and 1')
        config['sample_rate']=rate
    exp=Experiment(name=name,team_id=team_id,kind=kind,config=config,active=True)
    db.add(exp); db.commit(); db.refresh(exp)
    return {'id':exp.id,'name':exp.name,'kind':exp.kind,'active':exp.active}


@app.get('/api/experiments')
def list_experiments(authorization:str|None=Header(default=None),db:Session=Depends(get_db)):
    admin(authorization)
    return [{'id':e.id,'name':e.name,'team_id':e.team_id,'kind':e.kind,'config':e.config,'active':e.active} for e in db.scalars(select(Experiment).order_by(Experiment.id)).all()]


@app.patch('/api/experiments/{experiment_id}')
def update_experiment(experiment_id:int,payload:dict,authorization:str|None=Header(default=None),db:Session=Depends(get_db)):
    admin(authorization); exp=db.get(Experiment,experiment_id)
    if not exp: raise HTTPException(404,'Experiment not found')
    if 'active' in payload: exp.active=bool(payload['active'])
    db.commit(); return {'ok':True,'active':exp.active}


@app.post('/api/experiments/{experiment_id}/feedback')
def add_experiment_feedback(experiment_id:int,payload:dict,authorization:str|None=Header(default=None),db:Session=Depends(get_db)):
    admin(authorization); exp=db.get(Experiment,experiment_id)
    if not exp or exp.kind!='ab': raise HTTPException(404,'A/B experiment not found')
    variant=str(payload.get('variant','')); score=payload.get('score')
    names={v['name'] for v in exp.config.get('variants',[])}
    if variant not in names or not isinstance(score,(int,float)) or not 0<=score<=1 or not payload.get('request_id'):
        raise HTTPException(400,'request_id, valid variant, and score 0..1 are required')
    row=ExperimentFeedback(experiment_id=exp.id,request_id=str(payload['request_id']),variant=variant,score=float(score))
    db.add(row); db.commit(); return {'ok':True}


@app.get('/api/experiments/{experiment_id}/feedback')
def list_experiment_feedback(experiment_id:int,authorization:str|None=Header(default=None),db:Session=Depends(get_db)):
    admin(authorization); exp=db.get(Experiment,experiment_id)
    if not exp or exp.kind!='ab': raise HTTPException(404,'A/B experiment not found')
    rows=db.scalars(select(ExperimentFeedback).where(
        ExperimentFeedback.experiment_id==exp.id
    ).order_by(ExperimentFeedback.created_at.desc(),ExperimentFeedback.id.desc())).all()
    return [{'request_id':row.request_id,'variant':row.variant,'score':row.score,
             'created_at':row.created_at.isoformat()} for row in rows]


@app.get('/api/experiments/{experiment_id}/report')
def experiment_report(experiment_id:int,authorization:str|None=Header(default=None),db:Session=Depends(get_db)):
    admin(authorization); exp=db.get(Experiment,experiment_id)
    if not exp: raise HTTPException(404,'Experiment not found')
    if exp.kind=='shadow':
        rows=db.scalars(select(ShadowResult).where(ShadowResult.experiment_id==exp.id)).all()
        n=len(rows)
        baseline_traces=db.scalars(select(Trace).where(Trace.request_id.in_([r.request_id for r in rows]))).all() if rows else []
        trace_by_id={t.request_id:t for t in baseline_traces}
        matched=[trace_by_id[r.request_id] for r in rows if r.request_id in trace_by_id]
        return {'id':exp.id,'name':exp.name,'kind':'shadow','requests':n,'errors':sum(r.error for r in rows),'candidate_mean_latency_ms':sum(r.latency_ms for r in rows)/n if n else 0,'baseline_mean_latency_ms':sum(t.latency_ms for t in matched)/len(matched) if matched else 0,'candidate_total_cost_inr':sum(r.cost_inr for r in rows),'baseline_total_cost_inr':sum(t.cost_inr for t in matched),'matched_baseline_requests':len(matched),'mean_answer_similarity':sum(r.answer_similarity for r in rows)/n if n else 0}
    configured=exp.config.get('variants',[])
    variants={v['name']:[] for v in configured}
    tag=f'|ab{exp.id}:'
    traces=db.scalars(select(Trace).where(Trace.route.contains(tag))).all()
    for trace in traces:
        if tag in trace.route:
            variant_index=trace.route.split(tag,1)[1].split('|',1)[0]
            if variant_index.isdigit() and int(variant_index)<len(configured):
                variants[configured[int(variant_index)]['name']].append(trace)
    feedback=db.scalars(select(ExperimentFeedback).where(ExperimentFeedback.experiment_id==exp.id)).all()
    report={}
    for variant,rows in variants.items():
        n=len(rows); scores=[f.score for f in feedback if f.variant==variant]
        schema_rows=[r for r in rows if r.route.endswith('|sp') or r.route.endswith('|sf')]
        schema_pass=sum(r.route.endswith('|sp') for r in schema_rows)
        report[variant]={'requests':n,'errors':sum(r.error for r in rows),'mean_latency_ms':sum(r.latency_ms for r in rows)/n if n else 0,'cost_inr':sum(r.cost_inr for r in rows),'schema_pass_rate':schema_pass/len(schema_rows) if schema_rows else None,'feedback_count':len(scores),'mean_feedback':sum(scores)/len(scores) if scores else None}
    return {'id':exp.id,'name':exp.name,'kind':'ab','variants':report}


@app.get('/api/refund-approvals')
def list_refund_approvals(status:str='pending',authorization:str|None=Header(default=None),db:Session=Depends(get_db)):
    admin(authorization)
    if status not in ('pending','approved','rejected','all'):
        raise HTTPException(400,'status must be pending, approved, rejected, or all')
    query=select(RefundApproval).order_by(RefundApproval.created_at.desc())
    if status!='all': query=query.where(RefundApproval.status==status)
    return [{'id':a.id,'order_id':a.order_id,'amount_inr':a.amount_inr,'status':a.status,'request_reason':a.request_reason,'decision_reason':a.decision_reason,'reviewer':a.reviewer,'created_at':a.created_at.isoformat(),'reviewed_at':a.reviewed_at.isoformat() if a.reviewed_at else None} for a in db.scalars(query).all()]


@app.get('/api/refund-requests/status')
def refund_request_statuses(authorization:str|None=Header(default=None),db:Session=Depends(get_db)):
    admin(authorization)
    rows=[]
    seen_order_ids=set()
    status_labels={'pending':'Processing','approved':'Approved','rejected':'Rejected'}
    approvals=db.scalars(select(RefundApproval).order_by(RefundApproval.created_at.desc())).all()
    for approval in approvals:
        seen_order_ids.add(approval.order_id)
        rows.append({
            'order_id':approval.order_id,
            'amount_inr':approval.amount_inr,
            'status':status_labels.get(approval.status,approval.status.title()),
            'request_reason':approval.request_reason or 'No request reason recorded.',
            'decision_reason':approval.decision_reason or (
                'Awaiting human review.' if approval.status=='pending' else 'No reviewer note recorded.'
            ),
            'approver':approval.reviewer or (
                'Awaiting reviewer' if approval.status=='pending' else 'Admin'
            ),
        })
    finalized_orders=db.scalars(select(Order).where(Order.refund_status.in_(('issued','rejected')))).all()
    for order in finalized_orders:
        if order.id in seen_order_ids:
            continue
        rejected=order.refund_status=='rejected'
        if rejected and order.status!='delivered':
            reason='Order is not marked delivered.'
        elif rejected and order.days_since_delivery>7:
            reason='Order is outside the 7-day refund window.'
        elif rejected:
            reason='Order is not eligible for a refund under the current policy.'
        else:
            reason='Eligible refund automatically issued under the ₹2,000 approval threshold.'
        rows.append({
            'order_id':order.id,
            'amount_inr':order.amount,
            'status':'Rejected' if rejected else 'Approved',
            'request_reason':order.reason or 'No request reason recorded.',
            'decision_reason':reason,
            'approver':'Refund policy' if rejected else 'Automatic policy',
        })
    return rows


@app.post('/api/refund-approvals/simulate')
def simulate_refund_request(payload:dict,authorization:str|None=Header(default=None),db:Session=Depends(get_db)):
    admin(authorization)
    order_id=str(payload.get('order_id','')).strip()
    customer_name=str(payload.get('customer_name','')).strip()
    submitter=str(payload.get('submitter','')).strip()
    reason=str(payload.get('reason','')).strip()
    scenario=payload.get('order_status','delivered')
    try:
        amount=float(payload.get('amount_inr',0))
        days_since_delivery=int(payload.get('days_since_delivery',0))
    except (TypeError,ValueError):
        raise HTTPException(400,'Amount and days since delivery must be valid numbers')
    if not order_id.startswith('SIM-') or len(order_id)>40:
        raise HTTPException(400,'Simulation order ID must start with SIM- and be at most 40 characters')
    if not customer_name or len(customer_name)>120 or not submitter or len(submitter)>120:
        raise HTTPException(400,'Customer and team/user names are required and must be at most 120 characters')
    if not math.isfinite(amount) or amount<=0 or days_since_delivery<0:
        raise HTTPException(400,'Amount must be positive and days since delivery cannot be negative')
    scenario_statuses={
        'delivered':('delivered',reason),
        'not_delivered':('not_delivered',reason),
        'delivered_item_missing':('delivered',f'Item missing: {reason}'.strip()),
    }
    if scenario not in scenario_statuses:
        raise HTTPException(400,'Order status must be delivered, not_delivered, or delivered_item_missing')
    status,stored_reason=scenario_statuses[scenario]
    if db.get(Order,order_id):
        raise HTTPException(409,'Simulation order ID already exists')
    order=Order(id=order_id,customer_name=customer_name,amount=amount,status=status,
                days_since_delivery=days_since_delivery,
                reason=f'{submitter}: {stored_reason}'[:200])
    db.add(order); db.commit()
    # Reuse the refund agent's deterministic policy and approval behavior.
    from agent.refund_agent import tool as refund_tool
    result=refund_tool('issue_refund',{'order_id':order_id})
    return {'order_id':order_id,'submitter':submitter,**result}


@app.post('/api/refund-approvals/{approval_id}/decision')
def decide_refund_approval(approval_id:int,payload:dict,authorization:str|None=Header(default=None),db:Session=Depends(get_db)):
    admin(authorization); approval=db.get(RefundApproval,approval_id)
    if not approval: raise HTTPException(404,'Refund approval not found')
    decision=payload.get('decision')
    if decision not in ('approve','reject'): raise HTTPException(400,'decision must be approve or reject')
    decision_reason=str(payload.get('reason','')).strip()
    if not decision_reason: raise HTTPException(400,'Reviewer reasoning is required')
    status='approved' if decision=='approve' else 'rejected'
    result=db.execute(update(RefundApproval).where(
        RefundApproval.id==approval_id,RefundApproval.status=='pending'
    ).values(status=status,decision_reason=decision_reason[:2000],
             reviewer=str(payload.get('reviewer','admin'))[:120],reviewed_at=datetime.utcnow()))
    if result.rowcount!=1: raise HTTPException(409,'Approval has already been decided')
    db.commit()
    return {'approval_id':approval.id,'order_id':approval.order_id,'status':status}
