import time
from sqlalchemy.exc import IntegrityError
from shared.redis_client import client
from shared.db import SessionLocal, Base, engine
from shared.models import Trace

Base.metadata.create_all(bind=engine)
def run():
    r=client()
    if not r:
        print('Redis unavailable; trace worker idle'); return
    group='trace-workers'
    try: r.xgroup_create('tomato:traces',group,id='0',mkstream=True)
    except Exception: pass
    print('Trace worker started')
    while True:
        batches=r.xreadgroup(group,'worker-1',{'tomato:traces':'>'},count=50,block=30000)
        for _,messages in batches:
            for msg_id,event in messages:
                db=SessionLocal()
                try:
                    db.add(Trace(request_id=event['request_id'],team_id=int(event['team_id']),route=event['route'],provider=event['provider'],input_tokens=int(event['input_tokens']),output_tokens=int(event['output_tokens']),cost_inr=float(event['cost_inr']),latency_ms=int(event['latency_ms']),cache_hit=event['cache_hit']=='True',fallback=event['fallback']=='True',error=event['error']=='True'))
                    db.commit()
                except IntegrityError: db.rollback()
                finally: db.close()
                r.xack('tomato:traces',group,msg_id)

if __name__=='__main__': run()
