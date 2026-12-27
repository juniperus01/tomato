"""Small, throttled prompt/model comparison runner. Uses the gateway only."""
import os, json, time, re
from openai import OpenAI
from shared.config import settings
from shared.db import create_schema, SessionLocal
from shared.models import Prompt, PromptVersion, EvalDataset, EvalCase, EvalRun, EvalResult
from sqlalchemy import select
from gateway.billing import cost

CASES=[
 {'input':'Order T-1001 arrived damaged two days after delivery.','expected':'escalate'},
 {'input':'I received the wrong item yesterday; order T-1002.','expected':'review'},
 {'input':'Order T-1003 was delivered yesterday, is unused, and customer requests a return.','expected':'approve'},
 {'input':'Order T-1004 never arrived.','expected':'escalate'},
 {'input':'The package is missing and tracking stopped; T-1005.','expected':'escalate'},
 {'input':'Order T-1006 arrived with a broken screen.','expected':'escalate'},
 {'input':'Customer wants to return an unopened item delivered yesterday, T-1007.','expected':'approve'},
 {'input':'Order T-1008 was delivered 12 days ago and is now unwanted.','expected':'review'},
 {'input':'The item is defective and unsafe to use, order T-1009.','expected':'escalate'},
 {'input':'Customer asks whether a return is possible for T-1010, delivered 3 days ago.','expected':'review'},
 {'input':'Order T-1011 shows delivered but customer says it was not received.','expected':'escalate'},
 {'input':'Customer changed their mind about T-1012, delivered 2 days ago.','expected':'review'},
 {'input':'Order T-1013 arrived damaged after 9 days.','expected':'escalate'},
 {'input':'Customer received the wrong size for T-1014 and requests an exchange.','expected':'review'},
 {'input':'Order T-1015 is marked delivered but the box was empty.','expected':'escalate'},
 {'input':'A return is requested for T-1016, delivered yesterday and unused.','expected':'approve'},
 {'input':'Customer reports a cracked item in order T-1017.','expected':'escalate'},
 {'input':'Order T-1018 arrived correctly; customer asks how the return process works.','expected':'review'},
 {'input':'Customer reports non-delivery for T-1019 and needs help.','expected':'escalate'},
 {'input':'Customer wants to return T-1020 after delivery 4 days ago.','expected':'approve'},
]
PROMPTS={'v1':'You are a refund support assistant. Classify the case as approve, review, or escalate. Explain briefly. Case: {case}', 'v2':'Classify the refund case as approve, review, or escalate. Never promise a refund; follow policy and escalate damaged or missing deliveries. Case: {case}'}

def run(api_key=None):
    client=OpenAI(base_url=settings.gateway_url+'/v1',api_key=api_key or os.getenv('EVAL_API_KEY',''))
    if not client.api_key:
        raise RuntimeError('Set EVAL_API_KEY to a team key before running evaluations')
    create_schema()
    with SessionLocal() as db:
      prompt=db.scalar(select(Prompt).where(Prompt.name=='refund_eval'))
      if not prompt:
       prompt=Prompt(name='refund_eval',production_version=1); db.add(prompt); db.flush()
      existing={v.version:v for v in db.scalars(select(PromptVersion).where(PromptVersion.prompt_id==prompt.id)).all()}
      for version,template in PROMPTS.items():
       version_number=1 if version=='v1' else 2
       if version_number not in existing:
        db.add(PromptVersion(prompt_id=prompt.id,version=version_number,template=template.replace('Case: {case}','Case: {case}')))
      dataset=db.scalar(select(EvalDataset).where(EvalDataset.name=='refund_eval_v1'))
      if not dataset:
       dataset=EvalDataset(name='refund_eval_v1'); db.add(dataset); db.flush()
       for case in CASES: db.add(EvalCase(dataset_id=dataset.id,input=case['input'],expected=case['expected']))
      db.commit(); prompt_id=prompt.id; dataset_id=dataset.id
      prompt_versions={'v1':1,'v2':2}

    report_rows=[]
    for version,prompt in PROMPTS.items():
      for model in ('groq','gemini'):
       with SessionLocal() as db:
        run_row=EvalRun(dataset_id=dataset_id,prompt_version=version,model=model,status='running',metrics={})
        db.add(run_row); db.commit(); db.refresh(run_row); run_id=run_row.id
       with SessionLocal() as db:
        cases=db.scalars(select(EvalCase).where(EvalCase.dataset_id==dataset_id).order_by(EvalCase.id)).all()
        cases=[{'id':c.id,'input':c.input,'expected':c.expected} for c in cases]
       for case in cases:
        start=time.perf_counter()
        try:
         response=client.chat.completions.create(model=model,max_tokens=128,eval_run=True,messages=[{'role':'user','content':'Classify the refund case.'}],prompt_name='refund_eval',prompt_version=prompt_versions[version],prompt_variables={'case':case['input']})
         answer=response.choices[0].message.content or ''; usage=response.usage
         input_tokens=usage.prompt_tokens if usage else 0
         output_tokens=usage.completion_tokens if usage else 0
         expected=case['expected']
         match=re.search(r'\b(approve|review|escalate)\b',answer.lower())
         correct=bool(match and match.group(1)==expected)
         elapsed=(time.perf_counter()-start)*1000; actual_cost=cost(model,input_tokens,output_tokens)
         with SessionLocal() as db:
          db.add(EvalResult(run_id=run_id,case_id=case['id'],predicted=match.group(1) if match else 'unknown',correct=correct,latency_ms=elapsed,input_tokens=input_tokens,output_tokens=output_tokens,cost_inr=actual_cost))
          db.commit()
         report_rows.append({'version':version,'model':model,'case_id':case['id'],'latency_ms':round(elapsed,1),'input_tokens':input_tokens,'output_tokens':output_tokens,'estimated_cost_inr':round(actual_cost,8),'expected':expected,'correct':correct})
        except Exception as exc:
         elapsed=(time.perf_counter()-start)*1000
         with SessionLocal() as db:
          db.add(EvalResult(run_id=run_id,case_id=case['id'],predicted='unknown',correct=False,latency_ms=elapsed,error=str(exc)[:2000])); db.commit()
         report_rows.append({'version':version,'model':model,'case_id':case['id'],'error':str(exc)})
        time.sleep(1.5) # respect free provider quotas
       successes=[row for row in report_rows if row['version']==version and row['model']==model and not row.get('error')]
       summary={'cases':len(cases),'successful_cases':len(successes),'accuracy':sum(bool(row.get('correct')) for row in successes)/len(successes) if successes else None,'mean_latency_ms':round(sum(row['latency_ms'] for row in successes)/len(successes),1) if successes else None,'total_estimated_cost_inr':round(sum(row['estimated_cost_inr'] for row in successes),8)}
       with SessionLocal() as db:
        run_row=db.get(EvalRun,run_id); run_row.status='complete' if len(successes)==len(cases) else 'partial'; run_row.metrics=summary; run_row.completed_at=__import__('datetime').datetime.utcnow(); db.commit()
    summary_rows=[]
    for version in PROMPTS:
      for model in ('groq','gemini'):
       group=[row for row in report_rows if row['version']==version and row['model']==model]
       successes=[row for row in group if not row.get('error')]
       summary_rows.append({'version':version,'model':model,'cases':len(group),'successful_cases':len(successes),'accuracy':sum(bool(row.get('correct')) for row in successes)/len(successes) if successes else None,'mean_latency_ms':round(sum(row['latency_ms'] for row in successes)/len(successes),1) if successes else None,'total_estimated_cost_inr':round(sum(row['estimated_cost_inr'] for row in successes),8)})
    with open('eval_report.json','w') as f: json.dump({'summary':summary_rows,'results':report_rows},f,indent=2)
    print('Wrote eval_report.json')
if __name__=='__main__': run()
