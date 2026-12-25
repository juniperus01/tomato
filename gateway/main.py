
import json
import time
import uuid

from fastapi import FastAPI, Header, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from sqlalchemy import select
from jsonschema import validate as validate_schema, ValidationError

from shared.db import get_db, engine, Base
from shared.models import Team, Prompt, PromptVersion, Trace
from shared.security import authenticate
from shared.guardrails import redact, restore, blocked
from shared.config import settings

from gateway.providers import PROVIDERS, ProviderFailure
from gateway.router import order_providers
from gateway.resilience import (
    call_with_retry,
    breaker_failure,
    breaker_success,
    breaker_quota_exhausted
)

from gateway.cache import eligible, get as cache_get, put as cache_put
from gateway.billing import (
    check_rpm,
    reserve,
    cost,
    reconcile_reservation
)
from gateway.semantic_cache import (
    find as semantic_find,
    save as semantic_save
)


app = FastAPI(title='Tomato LLM Gateway', version='1.0.0')

Base.metadata.create_all(bind=engine)


@app.get('/health')
def health():
    return {
        'status': 'ok',
        'service': 'gateway'
    }


@app.post('/v1/chat/completions')
async def chat_completions(
    request: Request,
    authorization: str | None = Header(default=None),
    x_tomato_chaos: str | None = Header(default=None),
    db: Session = Depends(get_db)
):
    started = time.perf_counter()
    request_id = str(uuid.uuid4())

    # ---------------------------------------------------------
    # AUTHENTICATION
    # ---------------------------------------------------------

    team_id = authenticate(db, authorization)
    team = db.get(Team, team_id)

    if not team:
        raise HTTPException(401, 'Team not found')

    body = await request.json()

    if not isinstance(body.get('messages'), list):
        raise HTTPException(400, 'messages must be an array')

    check_rpm(team_id, team.rpm)

    # ---------------------------------------------------------
    # PROMPT REGISTRY
    # ---------------------------------------------------------

    prompt_name = body.pop('prompt_name', None)
    variables = body.pop('prompt_variables', {})

    if prompt_name:
        prompt = db.scalar(
            select(Prompt).where(Prompt.name == prompt_name)
        )

        if not prompt:
            raise HTTPException(404, 'Prompt not found')

        version = db.scalar(
            select(PromptVersion).where(
                PromptVersion.prompt_id == prompt.id,
                PromptVersion.version == prompt.production_version
            )
        )

        if version:
            try:
                body['messages'].insert(
                    0,
                    {
                        'role': 'system',
                        'content': version.template.format(**variables)
                    }
                )

            except KeyError as e:
                raise HTTPException(
                    400,
                    f'Missing prompt variable: {e}'
                )

    # ---------------------------------------------------------
    # PII REDACTION
    # ---------------------------------------------------------

    mappings = {}
    contains_pii = False

    for i, msg in enumerate(body['messages']):
        content = msg.get('content')

        if isinstance(content, str):
            red = redact(content)

            body['messages'][i]['content'] = red.text
            mappings.update(red.mapping)

            contains_pii |= bool(red.mapping)

    full_text = ' '.join(
        m.get('content', '')
        for m in body['messages']
        if isinstance(m.get('content'), str)
    )

    topic = blocked(full_text, team.blocked_topics)

    if topic:
        raise HTTPException(
            403,
            {
                'error': {
                    'message': f'Blocked topic: {topic}',
                    'type': 'policy_violation'
                }
            }
        )

    # ---------------------------------------------------------
    # REQUEST CONFIGURATION
    # ---------------------------------------------------------

    schema = body.pop('response_json_schema', None)
    body.pop('route', None)

    requested_model = body.get('model', 'auto')
    policy = team.policy

    body['model'] = requested_model

    cacheable = eligible(body, mappings) and not schema

    # ---------------------------------------------------------
    # CACHE LOOKUP
    # ---------------------------------------------------------

    if cacheable and not body.get('stream'):

        hit = cache_get(team_id, body)

        if not hit:
            semantic = await semantic_find(team_id, body)

            if semantic:
                hit = {
                    'id': 'semantic-cache',
                    'object': 'chat.completion',
                    'model': body.get('model', 'auto'),
                    'choices': [
                        {
                            'index': 0,
                            'message': {
                                'role': 'assistant',
                                'content': semantic['answer']
                            },
                            'finish_reason': 'stop'
                        }
                    ],
                    'usage': {
                        'prompt_tokens': 0,
                        'completion_tokens': 0,
                        'total_tokens': 0
                    }
                }

        if hit:
            _trace(
                request_id,
                team_id,
                policy,
                'cache',
                0,
                0,
                0,
                (time.perf_counter() - started) * 1000,
                True,
                False,
                False
            )

            return hit

    # ---------------------------------------------------------
    # BUDGET RESERVATION
    # ---------------------------------------------------------

    reserve(team)

    # ---------------------------------------------------------
    # CHAOS TESTING
    # ---------------------------------------------------------

    chaos = None

    if x_tomato_chaos and x_tomato_chaos.startswith(
        'fail-provider='
    ):
        chaos = x_tomato_chaos.split('=', 1)[1].strip()

    # ---------------------------------------------------------
    # PROVIDER ROUTING
    # ---------------------------------------------------------

    providers = await order_providers(policy, chaos)

    explicit_provider = requested_model in (
        'groq',
        'gemini',
        'mock'
    )

    # Prefer explicitly requested provider when healthy.
    if explicit_provider and requested_model in providers:
        providers = (
            [requested_model]
            + [p for p in providers if p != requested_model]
        )

    # If an explicitly requested provider is unavailable,
    # another healthy provider will be selected.
    if not providers:
        reconcile_reservation(team_id, 0, 0)

        raise HTTPException(
            503,
            'No healthy providers'
        )

    # An explicit provider excluded by the breaker or chaos
    # testing already means this request is a fallback.
    initially_fallback = (
        explicit_provider
        and requested_model not in providers
    )

    # ---------------------------------------------------------
    # STREAMING RESPONSE
    # ---------------------------------------------------------

    if body.get('stream'):

        async def events():

            chosen = None
            fallback = initially_fallback

            usage = {
                'prompt_tokens': 0,
                'completion_tokens': 0
            }

            for idx, name in enumerate(providers):

                response_started = False

                try:
                    stream = PROVIDERS[name].stream(body)

                    async for chunk in stream:

                        # Capture usage information.
                        if chunk.get('usage'):
                            usage['prompt_tokens'] = (
                                chunk['usage'].get(
                                    'prompt_tokens', 0
                                )
                            )

                            usage['completion_tokens'] = (
                                chunk['usage'].get(
                                    'completion_tokens', 0
                                )
                            )

                        output_chunk = dict(chunk)

                        # Remove top-level reasoning metadata.
                        top_channel = output_chunk.pop(
                            'channel',
                            None
                        )

                        output_chunk.pop('reasoning', None)
                        output_chunk.pop('reasoning_content', None)

                        choices = output_chunk.get('choices') or []
                        filtered_choices = []

                        for original_choice in choices:

                            choice = dict(original_choice)

                            delta = dict(
                                choice.get('delta') or {}
                            )

                            # Remove internal reasoning.
                            delta.pop('reasoning', None)
                            delta.pop('reasoning_content', None)

                            choice.pop('reasoning', None)
                            choice.pop('reasoning_content', None)

                            channel = (
                                delta.pop('channel', None)
                                or choice.pop('channel', None)
                                or top_channel
                            )

                            if channel in (
                                'analysis',
                                'reasoning'
                            ):
                                continue

                            # Restore PII in visible content.
                            if isinstance(
                                delta.get('content'),
                                str
                            ):
                                delta['content'] = restore(
                                    delta['content'],
                                    mappings
                                )

                            choice['delta'] = delta

                            if (
                                not delta
                                and not choice.get('finish_reason')
                            ):
                                continue

                            filtered_choices.append(choice)

                        output_chunk['choices'] = filtered_choices

                        # Forward visible or usage-only chunks.
                        if (
                            filtered_choices
                            or output_chunk.get('usage')
                        ):

                            chosen = name
                            response_started = True

                            yield (
                                'data: '
                                + json.dumps(
                                    output_chunk,
                                    ensure_ascii=False
                                )
                                + '\n\n'
                            )

                    # Provider completed successfully.
                    breaker_success(name)

                    chosen = chosen or name
                    break

                except Exception as exc:

                    # Quota exhaustion should immediately open
                    # the provider's quota circuit.
                    if (
                        isinstance(exc, ProviderFailure)
                        and exc.quota_exhausted
                    ):
                        breaker_quota_exhausted(name)

                    else:
                        breaker_failure(name)

                    fallback = True

                    # Never switch providers after sending
                    # response data to the client.
                    if response_started:

                        reconcile_reservation(
                            team_id,
                            0,
                            0
                        )

                        yield (
                            'data: '
                            + json.dumps({
                                'error': {
                                    'message': (
                                        'Provider failed after '
                                        'streaming began; '
                                        'fallback is unsafe'
                                    )
                                }
                            })
                            + '\n\n'
                        )

                        yield 'data: [DONE]\n\n'
                        return

                    # No data has been sent. Fallback is safe.
                    if idx == len(providers) - 1:

                        reconcile_reservation(
                            team_id,
                            0,
                            0
                        )

                        yield (
                            'data: '
                            + json.dumps({
                                'error': {
                                    'message': 'All providers failed'
                                }
                            })
                            + '\n\n'
                        )

                        yield 'data: [DONE]\n\n'
                        return

                    continue

            # -------------------------------------------------
            # STREAMING BILLING AND TRACE
            # -------------------------------------------------

            inp = usage['prompt_tokens']
            out = usage['completion_tokens']

            spent = cost(chosen or 'mock', inp, out)

            _reconcile(
                db,
                team,
                spent,
                inp + out
            )

            _trace(
                request_id,
                team_id,
                policy,
                chosen or 'mock',
                inp,
                out,
                spent,
                (time.perf_counter() - started) * 1000,
                False,
                fallback,
                False
            )

            yield 'data: [DONE]\n\n'

        return StreamingResponse(
            events(),
            media_type='text/event-stream',
            headers={
                'Cache-Control': 'no-cache',
                'X-Accel-Buffering': 'no'
            }
        )

    # ---------------------------------------------------------
    # NON-STREAMING RESPONSE
    # ---------------------------------------------------------

    chosen = None
    result = None
    fallback = initially_fallback
    last_error = None

    for idx, name in enumerate(providers):

        try:
            result = await call_with_retry(
                PROVIDERS[name],
                body
            )

            chosen = name

            fallback = (
                initially_fallback
                or idx > 0
                or (
                    explicit_provider
                    and name != requested_model
                )
            )

            break

        except Exception as exc:
            last_error = str(exc)
            fallback = True

    if result is None:

        reconcile_reservation(
            team_id,
            0,
            0
        )

        raise HTTPException(
            502,
            {
                'error': {
                    'message': 'All providers failed',
                    'detail': last_error
                }
            }
        )

    data = (
        result.model_dump()
        if hasattr(result, 'model_dump')
        else result
    )

    # ---------------------------------------------------------
    # REMOVE INTERNAL REASONING METADATA
    # ---------------------------------------------------------

    for choice in data.get('choices', []):

        message = choice.get('message')

        if isinstance(message, dict):
            message.pop('reasoning', None)
            message.pop('reasoning_content', None)
            message.pop('analysis', None)

    # ---------------------------------------------------------
    # RESTORE PII
    # ---------------------------------------------------------

    content = (
        data.get('choices', [{}])[0]
        .get('message', {})
        .get('content')
    )

    if isinstance(content, str):
        data['choices'][0]['message']['content'] = restore(
            content,
            mappings
        )

    inp = data.get('usage', {}).get('prompt_tokens', 0)
    out = data.get('usage', {}).get('completion_tokens', 0)

    # ---------------------------------------------------------
    # JSON SCHEMA VALIDATION AND REPAIR
    # ---------------------------------------------------------

    if schema:

        try:
            parsed = json.loads(
                data['choices'][0]['message'].get('content') or '{}'
            )

            validate_schema(parsed, schema)

        except (ValueError, ValidationError, KeyError):

            repair_body = {
                'model': 'auto',
                'messages': body['messages'] + [
                    {
                        'role': 'assistant',
                        'content': data['choices'][0]['message'].get(
                            'content',
                            ''
                        )
                    },
                    {
                        'role': 'user',
                        'content': (
                            'Return corrected JSON only, matching this '
                            'JSON schema: '
                            + json.dumps(schema)
                        )
                    }
                ],
                'temperature': 0
            }

            for name in providers:

                try:
                    fixed = await call_with_retry(
                        PROVIDERS[name],
                        repair_body
                    )

                    fd = (
                        fixed.model_dump()
                        if hasattr(fixed, 'model_dump')
                        else fixed
                    )

                    # Do not expose reasoning in repaired output.
                    for choice in fd.get('choices', []):
                        message = choice.get('message')

                        if isinstance(message, dict):
                            message.pop('reasoning', None)
                            message.pop('reasoning_content', None)
                            message.pop('analysis', None)

                    parsed = json.loads(
                        fd['choices'][0]['message'].get(
                            'content',
                            ''
                        ) or '{}'
                    )

                    validate_schema(parsed, schema)

                    data['choices'][0]['message']['content'] = (
                        json.dumps(parsed)
                    )

                    break

                except Exception:
                    continue

            else:
                reconcile_reservation(
                    team_id,
                    0,
                    0
                )

                raise HTTPException(
                    502,
                    'JSON schema validation failed after one repair attempt'
                )

    # ---------------------------------------------------------
    # BILLING
    # ---------------------------------------------------------

    spent = cost(chosen, inp, out)

    _reconcile(
        db,
        team,
        spent,
        inp + out
    )

    # ---------------------------------------------------------
    # TRACE
    # ---------------------------------------------------------

    _trace(
        request_id,
        team_id,
        policy,
        chosen,
        inp,
        out,
        spent,
        (time.perf_counter() - started) * 1000,
        False,
        fallback,
        False
    )

    # ---------------------------------------------------------
    # CACHE STORAGE
    # ---------------------------------------------------------

    if cacheable:

        cache_put(
            team_id,
            body,
            data
        )

        answer = (
            data.get('choices', [{}])[0]
            .get('message', {})
            .get('content')
        )

        if answer:
            await semantic_save(
                team_id,
                body,
                answer,
                chosen
            )

    return data


# =============================================================
# BILLING RECONCILIATION
# =============================================================

def _reconcile(db, team, spent, tokens):

    reconcile_reservation(
        team.id,
        spent,
        tokens
    )

    team.spent_inr += spent
    team.tokens_used += tokens

    db.commit()


# =============================================================
# ASYNC TRACE LOGGING
# =============================================================

def _trace(
    request_id,
    team_id,
    route,
    provider,
    inp,
    out,
    spent,
    latency,
    hit,
    fallback,
    error
):

    try:
        from shared.redis_client import client

        r = client()

        if r:
            r.xadd(
                'tomato:traces',
                {
                    'request_id': request_id,
                    'team_id': team_id,
                    'route': route,
                    'provider': provider,
                    'input_tokens': inp,
                    'output_tokens': out,
                    'cost_inr': spent,
                    'latency_ms': int(latency),
                    'cache_hit': str(hit),
                    'fallback': str(fallback),
                    'error': str(error)
                },
                maxlen=100000,
                approximate=True
            )

    except Exception:
        # Trace queue must never block a customer request.
        pass
