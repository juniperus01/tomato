"""Persist gateway trace events idempotently from Redis Streams."""

import time
from sqlalchemy.exc import IntegrityError

from shared.db import SessionLocal, create_schema
from shared.models import Trace
from shared.redis_client import client


create_schema()


def run():
    redis = client()
    while not redis:
        print('Redis unavailable; retrying trace worker connection')
        time.sleep(5)
        redis = client()
    group = 'trace-workers'
    try:
        redis.xgroup_create('tomato:traces', group, id='0', mkstream=True)
    except Exception:
        pass
    print('Trace worker started')

    while True:
        claimed = []
        try:
            claimed = redis.xautoclaim(
                'tomato:traces', group, 'worker-1',
                min_idle_time=60000, start_id='0-0', count=50,
            )[1]
        except Exception:
            pass
        try:
            batches = [] if claimed else redis.xreadgroup(
                group, 'worker-1', {'tomato:traces': '>'}, count=50, block=30000
            )
        except Exception:
            time.sleep(2)
            continue
        messages = claimed + [msg for _, batch in batches for msg in batch]

        for message_id, event in messages:
            db = SessionLocal()
            persisted = True
            try:
                db.add(Trace(
                    request_id=event['request_id'],
                    team_id=int(event['team_id']),
                    route=event['route'],
                    provider=event['provider'],
                    input_tokens=int(event['input_tokens']),
                    output_tokens=int(event['output_tokens']),
                    cost_inr=float(event['cost_inr']),
                    latency_ms=int(event['latency_ms']),
                    cache_hit=event['cache_hit'] == 'True',
                    fallback=event['fallback'] == 'True',
                    error=event['error'] == 'True',
                ))
                db.commit()
            except IntegrityError:
                db.rollback()  # request_id unique makes replay idempotent
            except Exception:
                db.rollback()
                persisted = False
            finally:
                db.close()
            if persisted:
                try:
                    redis.xack('tomato:traces', group, message_id)
                except Exception:
                    pass


if __name__ == '__main__':
    run()
