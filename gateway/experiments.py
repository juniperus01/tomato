"""Stable experiment assignment and best-effort shadow queue helpers."""

import hashlib
import json
import asyncio

from sqlalchemy import or_, select

from shared.models import Experiment
from shared.redis_client import client


def active_experiment(db, team_id: int, kind: str):
    return db.scalar(
        select(Experiment)
        .where(
            Experiment.active.is_(True),
            Experiment.kind == kind,
            or_(Experiment.team_id == team_id, Experiment.team_id.is_(None)),
        )
        .order_by(Experiment.id.desc())
    )


def sticky_variant(experiment: Experiment, team_id: int, sticky_key: str):
    variants = experiment.config.get('variants', [])
    total = sum(float(item['weight']) for item in variants)
    if not variants or total <= 0:
        return None
    digest = hashlib.sha256(
        f'{team_id}:{experiment.id}:{sticky_key}'.encode()
    ).digest()
    bucket = int.from_bytes(digest[:8], 'big') / (2**64) * total
    for variant in variants:
        bucket -= float(variant['weight'])
        if bucket < 0:
            return variant
    return variants[-1]


def sampled(experiment: Experiment, request_id: str) -> bool:
    rate = float(experiment.config.get('sample_rate', 0))
    if rate <= 0:
        return False
    if rate >= 1:
        return True
    value = int.from_bytes(hashlib.sha256(request_id.encode()).digest()[:8], 'big')
    return value / 2**64 < rate


def enqueue_shadow(experiment_id: int, request_id: str, team_id: int,
                   baseline_provider: str, candidate: str, payload: dict,
                   baseline_answer: str) -> bool:
    """Queue sanitized tool-free input and answer; never block on persistence."""
    r = client()
    if not r:
        return False
    safe_payload = dict(payload)
    safe_payload['stream'] = False
    safe_payload.pop('tools', None)
    safe_payload.pop('tool_choice', None)
    try:
        event = {
            'experiment_id': str(experiment_id),
            'request_id': request_id,
            'team_id': str(team_id),
            'baseline_provider': baseline_provider,
            'candidate_provider': candidate,
            'payload': json.dumps(safe_payload, ensure_ascii=False),
            'baseline_answer': baseline_answer,
        }
        asyncio.get_running_loop().run_in_executor(
            None,
            lambda: r.xadd('tomato:shadow', event, maxlen=20000, approximate=True),
        )
        return True
    except Exception:
        return False
