"""Consumes shadow requests and stores aggregate-safe comparisons."""

import asyncio
import difflib
import json
import time

from sqlalchemy.exc import IntegrityError

from gateway.billing import cost
from gateway.providers import PROVIDERS
from shared.db import SessionLocal, create_schema
from shared.models import ShadowResult
from shared.redis_client import client


create_schema()


def run():
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    redis = client()
    while not redis:
        print('Redis unavailable; retrying shadow worker connection')
        time.sleep(5)
        redis = client()
    group = 'shadow-workers'
    try:
        redis.xgroup_create('tomato:shadow', group, id='0', mkstream=True)
    except Exception:
        pass
    print('Shadow worker started')
    while True:
        claimed = []
        try:
            claimed = redis.xautoclaim('tomato:shadow', group, 'shadow-1',
                                       min_idle_time=60000, start_id='0-0', count=10)[1]
        except Exception:
            pass
        try:
            batches = [] if claimed else redis.xreadgroup(
                group, 'shadow-1', {'tomato:shadow': '>'}, count=10, block=30000
            )
        except Exception:
            time.sleep(2)
            continue
        messages = claimed + [message for _, batch in batches for message in batch]
        for message_id, event in messages:
                started = time.perf_counter()
                failed = False
                tokens_in = tokens_out = 0
                similarity = 0.0
                try:
                    payload = json.loads(event['payload'])
                    payload.pop('tools', None)
                    payload.pop('tool_choice', None)
                    result = loop.run_until_complete(PROVIDERS[event['candidate_provider']].create(payload))
                    data = result.model_dump() if hasattr(result, 'model_dump') else result
                    candidate_answer = data.get('choices', [{}])[0].get('message', {}).get('content') or ''
                    baseline_answer = event.get('baseline_answer', '')
                    similarity = difflib.SequenceMatcher(None, baseline_answer, candidate_answer).ratio()
                    usage = data.get('usage') or {}
                    tokens_in = int(usage.get('prompt_tokens', 0))
                    tokens_out = int(usage.get('completion_tokens', 0))
                except Exception:
                    failed = True
                db = SessionLocal()
                persisted = True
                try:
                    db.add(ShadowResult(
                        experiment_id=int(event['experiment_id']),
                        request_id=event['request_id'],
                        baseline_provider=event['baseline_provider'],
                        candidate_provider=event['candidate_provider'],
                        latency_ms=(time.perf_counter() - started) * 1000,
                        cost_inr=cost(event['candidate_provider'], tokens_in, tokens_out),
                        answer_similarity=similarity,
                        error=failed,
                    ))
                    db.commit()
                except IntegrityError:
                    db.rollback()
                except Exception:
                    db.rollback()
                    persisted = False
                finally:
                    db.close()
                if persisted:
                    try:
                        redis.xack('tomato:shadow', group, message_id)
                    except Exception:
                        pass


if __name__ == '__main__':
    run()
