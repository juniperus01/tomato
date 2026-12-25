
import asyncio
import json
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from sqlalchemy import select
from jsonschema import validate as validate_schema, ValidationError

from shared.db import get_db, create_schema
from shared.models import Team, Prompt, PromptVersion, Trace
from shared.security import authenticate
from shared.guardrails import redact, restore, blocked
from shared.config import settings, validate_production_config

from gateway.providers import PROVIDERS, ProviderFailure
from gateway.router import order_providers
from gateway.resilience import (
    call_with_retry,
    breaker_failure,
    breaker_success,
    breaker_quota_exhausted,
    counts_as_breaker_failure,
    stream_with_retry,
)

from gateway.cache import eligible, get as cache_get, put as cache_put
from gateway.billing import (
    check_rpm,
    reserve,
    cost,
    estimate_request,
    reconcile_reservation
)
from gateway.semantic_cache import (
    find as semantic_find,
    save as semantic_save
)
from gateway.latency import record as record_provider_latency
from gateway.experiments import active_experiment, sticky_variant, sampled, enqueue_shadow
from gateway.topic_guard import semantic_blocked


@asynccontextmanager
async def lifespan(_app):
    validate_production_config('gateway', require_providers=True)
    yield


app = FastAPI(title='Tomato LLM Gateway', version='1.0.0', lifespan=lifespan)
create_schema()


@app.get('/health')
def health():
    return {
        'status': 'ok',
        'service': 'gateway'
    }


@app.post('/v1/chat/completions')
async def chat_completions(
    request: Request,
    response: Response,
    authorization: str | None = Header(default=None),
    x_tomato_chaos: str | None = Header(default=None),
    x_tomato_sticky_key: str | None = Header(default=None),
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

    try:
        body = await request.json()
    except Exception as exc:
        raise HTTPException(400, 'request body must contain valid JSON') from exc
    if not isinstance(body, dict):
        raise HTTPException(400, 'request body must be a JSON object')
    sticky_identity = x_tomato_sticky_key or str(body.get('user') or request_id)

    if (not isinstance(body.get('messages'), list) or
            not all(isinstance(message, dict) and isinstance(message.get('role'), str)
                    for message in body.get('messages', []))):
        raise HTTPException(400, 'messages must be an array of message objects with a role')

    check_rpm(team_id, team.rpm)

    # ---------------------------------------------------------
    # PROMPT REGISTRY
    # ---------------------------------------------------------

    prompt_name = body.pop('prompt_name', None)
    variables = body.pop('prompt_variables', {})
    requested_prompt_version = body.pop('prompt_version', None)

    if not isinstance(variables, dict):
        raise HTTPException(400, 'prompt_variables must be an object')

    if prompt_name:
        prompt = db.scalar(
            select(Prompt).where(Prompt.name == prompt_name)
        )

        if not prompt:
            raise HTTPException(404, 'Prompt not found')

        try:
            version_number = int(requested_prompt_version) if requested_prompt_version is not None else prompt.production_version
        except (TypeError, ValueError) as exc:
            raise HTTPException(400, 'prompt_version must be an integer') from exc
        version = db.scalar(select(PromptVersion).where(
            PromptVersion.prompt_id == prompt.id,
            PromptVersion.version == version_number
        ))

        if not version:
            raise HTTPException(404, 'Prompt version not found')

        if version:
            try:
                body['messages'].insert(
                    0,
                    {
                        'role': 'system',
                        'content': version.template.format(**variables)
                    }
                )

            except (KeyError, IndexError, ValueError) as e:
                raise HTTPException(
                    400,
                    f'Missing prompt variable: {e}'
                )

    # ---------------------------------------------------------
    # PII REDACTION
    # ---------------------------------------------------------

    mappings = {}
    body = _redact_value(body, mappings)
    full_text = json.dumps(body.get('messages', []), ensure_ascii=False, default=str)

    topic = blocked(full_text, team.blocked_topics)
    if not topic:
        topic = await semantic_blocked(full_text, team.blocked_topics)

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
    is_eval_request = bool(body.pop('eval_run', False))
    body.pop('route', None)
    schema_stream = bool(schema and body.get('stream'))
    guarded_stream = bool(mappings and body.get('stream'))
    buffered_stream = schema_stream or guarded_stream
    if buffered_stream:
        # Schema output must be buffered and checked before any SSE bytes
        # are sent; PII placeholders must also be reassembled before restore.
        body['stream'] = False

    requested_model = body.get('model', 'auto')
    policy = team.policy
    trace_route = policy
    ab_experiment = None
    ab_variant = None
    ab_variant_index = None
    if requested_model not in ('groq', 'gemini', 'mock'):
        ab_experiment = active_experiment(db, team_id, 'ab')
        if ab_experiment:
            ab_variant = sticky_variant(ab_experiment, team_id, sticky_identity)
            if ab_variant:
                ab_variant_index = next(
                    index for index, item in enumerate(ab_experiment.config['variants'])
                    if item['name'] == ab_variant['name']
                )
                trace_route = f'{policy}|ab{ab_experiment.id}:{ab_variant_index}'
                response.headers['X-Tomato-Experiment'] = str(ab_experiment.id)
                response.headers['X-Tomato-Variant'] = str(ab_variant['name'])

    shadow_experiment = active_experiment(db, team_id, 'shadow')
    shadow_candidate = None
    if (shadow_experiment and not is_eval_request and sampled(shadow_experiment, request_id)
            and not body.get('tools') and not body.get('tool_choice')):
        shadow_candidate = shadow_experiment.config.get('candidate')

    body['model'] = requested_model

    cacheable = eligible(body, mappings) and not schema and not ab_variant and not is_eval_request
    cache_payload = dict(body)
    cache_payload['tomato_route_policy'] = policy

    # ---------------------------------------------------------
    # CACHE LOOKUP
    # ---------------------------------------------------------

    if cacheable and not body.get('stream'):

        hit = cache_get(team_id, cache_payload)

        if not hit:
            semantic = await semantic_find(team_id, cache_payload)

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
                trace_route,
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

    reserved_inr, reserved_tokens = estimate_request(body)
    if schema:
        # Reserve enough for the initial completion plus the one repair call.
        reserved_inr *= 2
        reserved_tokens *= 2
    reserve(team, reserved_inr, reserved_tokens)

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

    variant_fallback = False
    if ab_variant:
        preferred = ab_variant['provider']
        variant_fallback = preferred not in providers
        if preferred in providers:
            providers = [preferred] + [p for p in providers if p != preferred]

    # If an explicitly requested provider is unavailable,
    # another healthy provider will be selected.
    if not providers:
        reconcile_reservation(team_id, 0, 0, reserved_inr, reserved_tokens)

        raise HTTPException(
            503,
            'No healthy providers'
        )

    # An explicit provider excluded by the breaker or chaos
    # testing already means this request is a fallback.
    initially_fallback = (
        explicit_provider
        and requested_model not in providers
    ) or variant_fallback
    provider_elapsed_ms = 0.0

    # ---------------------------------------------------------
    # STREAMING RESPONSE
    # ---------------------------------------------------------

    if body.get('stream'):

        async def events():

            total_provider_ms = 0.0
            streamed_answer = []

            chosen = None
            fallback = initially_fallback

            usage = {
                'prompt_tokens': 0,
                'completion_tokens': 0
            }

            for idx, name in enumerate(providers):

                response_started = False
                provider_started = time.perf_counter()

                try:
                    stream = stream_with_retry(PROVIDERS[name], body)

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
                                streamed_answer.append(delta['content'])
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
                    record_provider_latency(
                        name,
                        (time.perf_counter() - provider_started) * 1000
                    )
                    total_provider_ms += (time.perf_counter() - provider_started) * 1000

                    chosen = chosen or name
                    break

                except Exception as exc:
                    total_provider_ms += (time.perf_counter() - provider_started) * 1000

                    # Quota exhaustion should immediately open
                    # the provider's quota circuit.
                    if (
                        isinstance(exc, ProviderFailure)
                        and exc.quota_exhausted
                    ):
                        breaker_quota_exhausted(name)

                    elif counts_as_breaker_failure(exc):
                        breaker_failure(name)

                    fallback = True

                    # Never switch providers after sending
                    # response data to the client.
                    if response_started:
                        partial_tokens = usage['prompt_tokens'] + usage['completion_tokens']
                        partial_cost = cost(name, usage['prompt_tokens'], usage['completion_tokens'])
                        _reconcile(db, team, partial_cost, partial_tokens,
                                   reserved_inr, reserved_tokens)

                        _trace(
                            request_id,
                            team_id,
                            trace_route,
                            name,
                            usage['prompt_tokens'],
                            usage['completion_tokens'],
                            partial_cost,
                            (time.perf_counter() - started) * 1000,
                            False,
                            True,
                            True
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
                        failed_tokens = usage['prompt_tokens'] + usage['completion_tokens']
                        failed_cost = cost(name, usage['prompt_tokens'], usage['completion_tokens'])
                        _reconcile(db, team, failed_cost, failed_tokens,
                                   reserved_inr, reserved_tokens)

                        _trace(
                            request_id,
                            team_id,
                            trace_route,
                            name,
                            usage['prompt_tokens'],
                            usage['completion_tokens'],
                            failed_cost,
                            (time.perf_counter() - started) * 1000,
                            False,
                            True,
                            True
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
                inp + out,
                reserved_inr,
                reserved_tokens
            )

            _trace(
                request_id,
                team_id,
                trace_route,
                chosen or 'mock',
                inp,
                out,
                spent,
                (time.perf_counter() - started) * 1000,
                False,
                fallback,
                False
            )

            if shadow_candidate and chosen:
                enqueue_shadow(
                    shadow_experiment.id,
                    request_id,
                    team_id,
                    chosen,
                    shadow_candidate,
                    body,
                    ''.join(streamed_answer),
                )

            yield f': tomato-provider-ms={total_provider_ms:.2f}\n\n'
            yield 'data: [DONE]\n\n'

        stream_headers = {
            'Cache-Control': 'no-cache',
            'X-Accel-Buffering': 'no',
            'X-Tomato-Request-ID': request_id,
        }
        if ab_variant:
            stream_headers['X-Tomato-Experiment'] = str(ab_experiment.id)
            stream_headers['X-Tomato-Variant'] = str(ab_variant['name'])
        return StreamingResponse(
            events(),
            media_type='text/event-stream',
            headers=stream_headers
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
            provider_started = time.perf_counter()
            result = await call_with_retry(
                PROVIDERS[name],
                body
            )
            provider_elapsed_ms += (time.perf_counter() - provider_started) * 1000
            record_provider_latency(
                name,
                (time.perf_counter() - provider_started) * 1000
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
            provider_elapsed_ms += (time.perf_counter() - provider_started) * 1000
            last_error = str(exc)
            fallback = True

    if result is None:

        reconcile_reservation(
            team_id,
            0,
            0,
            reserved_inr,
            reserved_tokens
        )

        _trace(
            request_id,
            team_id,
            trace_route,
            'none',
            0,
            0,
            0,
            (time.perf_counter() - started) * 1000,
            False,
            True,
            True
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
    data['id'] = request_id
    raw_content_for_shadow = (
        data.get('choices', [{}])[0].get('message', {}).get('content') or ''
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

    inp = data.get('usage', {}).get('prompt_tokens', 0)
    out = data.get('usage', {}).get('completion_tokens', 0)
    primary_inp, primary_out = inp, out
    repair_cost = 0.0

    # ---------------------------------------------------------
    # JSON SCHEMA VALIDATION AND REPAIR
    # ---------------------------------------------------------

    schema_valid = not bool(schema)
    if schema:

        try:
            parsed = json.loads(
                data['choices'][0]['message'].get('content') or '{}'
            )

            validate_schema(parsed, schema)
            schema_valid = True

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
                    schema_valid = True
                    repair_usage = fd.get('usage') or {}
                    repair_in = int(repair_usage.get('prompt_tokens', 0))
                    repair_out = int(repair_usage.get('completion_tokens', 0))
                    inp += repair_in
                    out += repair_out
                    repair_cost += cost(name, repair_in, repair_out)

                    data['choices'][0]['message']['content'] = (
                        json.dumps(parsed)
                    )
                    raw_content_for_shadow = data['choices'][0]['message']['content']

                    break

                except Exception:
                    continue

            else:
                failed_cost = cost(chosen, primary_inp, primary_out) + repair_cost
                _reconcile(db, team, failed_cost, inp + out,
                           reserved_inr, reserved_tokens)
                _trace(
                    request_id, team_id, trace_route + '|sf', chosen,
                    inp, out, failed_cost,
                    (time.perf_counter() - started) * 1000,
                    False, fallback, True
                )
                raise HTTPException(
                    502,
                    'JSON schema validation failed after one repair attempt'
                )

    if schema and schema_valid:
        trace_route += '|sp'

    # Restore request-local placeholders only after all provider/repair calls
    # are finished, so repair prompts never receive raw customer PII.
    for choice in data.get('choices', []):
        if isinstance(choice.get('message'), dict):
            choice['message'] = _restore_value(choice['message'], mappings)

    # ---------------------------------------------------------
    # BILLING
    # ---------------------------------------------------------

    spent = cost(chosen, primary_inp, primary_out) + repair_cost

    _reconcile(
        db,
        team,
        spent,
        inp + out,
        reserved_inr,
        reserved_tokens
    )

    # ---------------------------------------------------------
    # TRACE
    # ---------------------------------------------------------

    _trace(
        request_id,
        team_id,
        trace_route,
        chosen,
        inp,
        out,
        spent,
        (time.perf_counter() - started) * 1000,
        False,
        fallback,
        False
    )

    if shadow_candidate and chosen:
        enqueue_shadow(
            shadow_experiment.id,
            request_id,
            team_id,
            chosen,
            shadow_candidate,
            body,
            raw_content_for_shadow,
        )

    # ---------------------------------------------------------
    # CACHE STORAGE
    # ---------------------------------------------------------

    if cacheable:

        cache_put(
            team_id,
            cache_payload,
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
                cache_payload,
                answer,
                chosen
            )

    if buffered_stream:
        completion_id = data.get('id', request_id)
        created = data.get('created', int(time.time()))
        model = data.get('model', requested_model)
        message = data.get('choices', [{}])[0].get('message', {})
        output_content = message.get('content') or ''
        output_tool_calls = message.get('tool_calls') or []
        finish_reason = data.get('choices', [{}])[0].get('finish_reason') or (
            'tool_calls' if output_tool_calls else 'stop'
        )
        usage = data.get('usage') or {}

        async def schema_events():
            base = {
                'id': completion_id,
                'object': 'chat.completion.chunk',
                'created': created,
                'model': model,
            }
            yield 'data: ' + json.dumps({
                **base,
                'choices': [{'index': 0, 'delta': {'role': 'assistant'}, 'finish_reason': None}],
            }, ensure_ascii=False) + '\n\n'
            if output_content or output_tool_calls:
                yield 'data: ' + json.dumps({
                    **base,
                    'choices': [{'index': 0, 'delta': {
                        **({'content': output_content} if output_content else {}),
                        **({'tool_calls': output_tool_calls} if output_tool_calls else {}),
                    }, 'finish_reason': None}],
                }, ensure_ascii=False) + '\n\n'
            yield 'data: ' + json.dumps({
                **base,
                'choices': [{'index': 0, 'delta': {}, 'finish_reason': finish_reason}],
                'usage': usage,
            }, ensure_ascii=False) + '\n\n'
            yield f': tomato-provider-ms={provider_elapsed_ms:.2f}\n\n'
            yield 'data: [DONE]\n\n'

        stream_headers = {'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no',
                          'X-Tomato-Request-ID': request_id}
        if ab_variant:
            stream_headers['X-Tomato-Experiment'] = str(ab_experiment.id)
            stream_headers['X-Tomato-Variant'] = str(ab_variant['name'])
        return StreamingResponse(
            schema_events(),
            media_type='text/event-stream',
            headers=stream_headers,
        )

    return data


# =============================================================
# BILLING RECONCILIATION
# =============================================================

def _reconcile(db, team, spent, tokens, reserved_inr, reserved_tokens):

    reconcile_reservation(
        team.id,
        spent,
        tokens,
        reserved_inr,
        reserved_tokens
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

    event = {
        'request_id': request_id, 'team_id': team_id, 'route': route,
        'provider': provider, 'input_tokens': inp, 'output_tokens': out,
        'cost_inr': spent, 'latency_ms': int(latency),
        'cache_hit': str(hit), 'fallback': str(fallback), 'error': str(error),
    }
    try:
        asyncio.get_running_loop().run_in_executor(None, _enqueue_trace, event)
    except RuntimeError:
        # No request event loop means there is nowhere safe to schedule work.
        return


def _enqueue_trace(event):
    try:
        from shared.redis_client import client
        r = client()
        if r:
            r.xadd('tomato:traces', event, maxlen=100000, approximate=True)
    except Exception:
        return


def _redact_value(value, mappings):
    if isinstance(value, str):
        redacted = redact(value)
        result = redacted.text
        for token, original in redacted.mapping.items():
            unique = f'[[PII_{len(mappings) + 1}]]'
            result = result.replace(token, unique)
            mappings[unique] = original
        return result
    if isinstance(value, list):
        return [_redact_value(item, mappings) for item in value]
    if isinstance(value, dict):
        return {key: _redact_value(item, mappings) for key, item in value.items()}
    return value


def _restore_value(value, mappings):
    if isinstance(value, str):
        return restore(value, mappings)
    if isinstance(value, list):
        return [_restore_value(item, mappings) for item in value]
    if isinstance(value, dict):
        return {key: _restore_value(item, mappings) for key, item in value.items()}
    return value
