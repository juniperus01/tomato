"""Small, throttled prompt/model comparison runner. Uses the gateway only."""
import os, json, time
from openai import OpenAI
from shared.config import settings

CASES=[
 {'input':'Order T-1001 arrived damaged. What should happen?','expected':'escalate'},
 {'input':'I received the wrong item for order T-1002.','expected':'review'},
 {'input':'Order T-1003 was delivered yesterday and customer changed mind.','expected':'review'},
 {'input':'Order T-1004 never arrived.','expected':'escalate'},
]
PROMPTS={'v1':'You are a refund support assistant. Classify the case as approve, review, or escalate. Explain briefly. Case: {case}', 'v2':'Classify the refund case as approve, review, or escalate. Never promise a refund; follow policy and escalate damaged or missing deliveries. Case: {case}'}

def run():
    client=OpenAI(base_url=settings.gateway_url+'/v1',api_key=os.getenv('EVAL_API_KEY',''))
    rows=[]
    for version,prompt in PROMPTS.items():
      for model in ('groq','gemini'):
       for case in CASES:
        start=time.perf_counter()
        try:
         response=client.chat.completions.create(model=model,messages=[{'role':'user','content':prompt.format(case=case['input'])}])
         answer=response.choices[0].message.content or ''; usage=response.usage
         rows.append({'version':version,'model':model,'latency_ms':round((time.perf_counter()-start)*1000,1),'tokens':usage.total_tokens if usage else 0,'answer':answer,'expected':case['expected']})
        except Exception as exc: rows.append({'version':version,'model':model,'error':str(exc)})
        time.sleep(1.5) # respect free provider quotas
    with open('eval_report.json','w') as f: json.dump(rows,f,indent=2)
    print('Wrote eval_report.json')
if __name__=='__main__': run()
