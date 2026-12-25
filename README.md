# Tomato AI Platform

An OpenAI-compatible internal LLM gateway and control plane for Tomato. Built with Python/FastAPI, PostgreSQL + pgvector, Redis, Groq, Gemini and Streamlit. The code is designed as a hackathon reference implementation, not a production-certified platform.

## Architecture

```text
Tomato teams / refund agent
          |
          v
 FastAPI Gateway :8000  (hot path)
 auth + RPM + budget -> PII/topic guardrails -> exact/semantic cache -> router
          |                                      |
          |                                      +--> Groq / Gemini / mock
          +--> Redis Streams (non-blocking trace event)
                         |
                         v
                trace worker container
                         |
                         v
             Neon/local Postgres + pgvector
                         ^
          Platform API :8001 <--> Streamlit :8501
          teams / keys / policies / prompts / dashboard / evals
```

## What is implemented

- `POST /v1/chat/completions`: OpenAI-style request/response, SSE streaming, standard tool definitions/tool calls forwarded to providers.
- Per-team bearer keys stored as SHA-256 hashes; `auto` and unknown model names use the team's routing policy.
- Groq, Gemini OpenAI-compatible adapters, and deterministic mock provider.
- Cheapest / fastest (initial provider preference) / best-quality routing, retries with exponential backoff, Redis circuit breaker and request-scoped `X-Tomato-Chaos: fail-provider=<name>`.
- Per-team RPM enforcement and atomic Redis INR/token reservations with reconciliation from provider usage when returned.
- Phone, email, Aadhaar and PAN redaction before provider requests; keyword blocked-topic policy.
- Exact Redis cache plus optional pgvector semantic cache. Semantic matching is scoped by team, route/parameters and extracted identifiers; tool calls and PII requests are not cached. Gemini embedding API is used only when configured.
- JSON-schema response validation and one repair attempt (non-streaming requests).
- Prompt registry with immutable versions and production promotion without redeployment.
- Redis Stream trace events and independent worker writing traces to Postgres; dashboard metrics.
- Refund agent with `get_order`, `check_refund_policy`, `issue_refund`, `escalate`; policy is enforced in code and refund issuance is idempotent.
- Streamlit team and prompt admin UI.

## Important implementation limits to disclose

This is a working hackathon baseline and needs hardening before production. Provider pricing constants are illustrative INR estimates and must be updated from current provider price/usage documentation. `fastest` currently uses a static preference order rather than a statistically robust rolling p50. Streaming usage depends on provider support for usage chunks; where usage is omitted, accounting cannot match provider billing exactly. The repair path and schema validation are for non-streaming completions. PII regex coverage is heuristic and does not guarantee detection of every split/chunked or Hindi-context PII case. Semantic cache is optional and gracefully falls back when embeddings/pgvector are unavailable. Budget reservations are conservative; Redis is the cross-instance enforcement source. The free hosting plan sleeps and has quotas; it cannot guarantee high availability.

Do not claim that all M1–M8 acceptance criteria are fully production-complete without running the listed tests and completing the hardening items below. In particular, benchmark 50 concurrent streams locally and publish measured results rather than inventing numbers.

## Prerequisites

- Python 3.11+
- Docker Desktop / Docker Engine with Compose
- VS Code (recommended extensions: Python, Docker)
- Free accounts/API keys: Groq and Google AI Studio (Gemini)

## Local setup (VS Code)

1. Clone your repository and open the `tomato` folder in VS Code.
2. Copy environment template:

   ```bash
   cp .env.example .env
   ```

3. Add your `GROQ_API_KEY` and `GEMINI_API_KEY` to `.env`. Keep `.env` out of Git. Set a new `ADMIN_TOKEN`.
4. Start services:

   ```bash
   docker compose up --build
   ```

5. Check services:

   - Gateway: http://localhost:8000/health
   - Platform: http://localhost:8001/health
   - Swagger: http://localhost:8000/docs and http://localhost:8001/docs
   - Admin UI: http://localhost:8501

6. Create a team/key using the platform API:

   ```bash
   curl -X POST http://localhost:8001/api/teams \
     -H 'Authorization: Bearer change-me' -H 'Content-Type: application/json' \
     -d '{"name":"refund-agent","rpm":60,"budget_inr":100,"token_budget":100000,"policy":"cheapest"}'
   ```

   Copy the returned `api_key`. Put it in `AGENT_API_KEY` when running the agent.
7. Seed mock orders:

   ```bash
   docker compose exec platform python -m agent.seed_orders
   ```

8. Run the reference agent:

   ```bash
   docker compose exec -e AGENT_API_KEY=YOUR_KEY platform python -m agent.refund_agent
   ```

   Example customer input: `Please check order T-1001. It arrived damaged.`

## Test hooks

Set `ENABLE_EVAL_HOOKS=true` in `.env` and restart services.

```bash
curl -X POST http://localhost:8001/api/eval/team \
  -H 'Content-Type: application/json' \
  -d '{"rpm":30,"budget_inr":20,"blocked_topics":["gambling"]}'

curl http://localhost:8001/api/eval/providers
```

The chaos header is request-scoped and does not intentionally mutate shared breaker state:

```bash
curl http://localhost:8000/v1/chat/completions \
  -H 'Authorization: Bearer YOUR_TEAM_KEY' \
  -H 'Content-Type: application/json' \
  -H 'X-Tomato-Chaos: fail-provider=groq' \
  -d '{"model":"auto","messages":[{"role":"user","content":"Hello Tomato"}]}'
```

Provider names accepted by the chaos header: `groq`, `gemini`, `mock`.

## OpenAI SDK usage

```python
from openai import OpenAI
client = OpenAI(base_url='http://localhost:8000/v1', api_key='YOUR_TEAM_KEY')
response = client.chat.completions.create(
    model='auto',
    messages=[{'role':'user','content':'Summarise this refund request'}],
)
print(response.choices[0].message.content)
```

Streaming:

```python
stream = client.chat.completions.create(
    model='auto', messages=[{'role':'user','content':'Explain refund policy'}], stream=True
)
for chunk in stream:
    print(chunk.choices[0].delta.content or '', end='')
```

## Prompt registry

Create an immutable version:

```bash
curl -X POST http://localhost:8001/api/prompts \
 -H 'Authorization: Bearer change-me' -H 'Content-Type: application/json' \
 -d '{"name":"refund_triage","template":"Classify this refund request for {customer}: {case}"}'
```

Promote version 2 without deploying:

```bash
curl -X POST http://localhost:8001/api/prompts/refund_triage/promote/2 \
 -H 'Authorization: Bearer change-me'
```

Use it from the gateway with `prompt_name` and `prompt_variables` fields in the chat request.

## Tests

```bash
python -m venv .venv
source .venv/bin/activate       # Windows: .venv\\Scripts\\activate
pip install -r requirements.txt
pytest -q
```

## Deployment using free tiers

- Create Neon PostgreSQL with pgvector enabled; copy its SQLAlchemy-compatible URL into `DATABASE_URL` (change driver to `postgresql+psycopg://`).
- Create Upstash Redis; set `REDIS_URL`.
- Deploy gateway and platform as separate Render web services from the same public repo and Dockerfile, with different start commands:
  - `uvicorn gateway.main:app --host 0.0.0.0 --port $PORT`
  - `uvicorn platform_service.main:app --host 0.0.0.0 --port $PORT`
- Deploy trace worker as a separate process only if the hosting tier supports it; otherwise use the platform container's worker process/supervisor. The Compose configuration runs it separately locally.
- Deploy Streamlit Community Cloud with `ui/admin.py`, and set `PLATFORM_URL` and `ADMIN_TOKEN` secrets.
- Set all provider keys as deployment secrets. Never commit `.env` or keys.
- Free Render web services sleep after inactivity and free plans may not provide durable background workers. Wake both services before a demo and keep the gateway warm during the judging window.

## Load test and engineering evidence

Do not put made-up performance numbers in the submission. Run the benchmark on the machine used for development, record CPU/RAM, and report provider-excluded gateway overhead. Add a Locust scenario for 50 concurrent SSE users before claiming G2. A free cloud instance is unlikely to meet the 50 ms p95 target. Provider rate limits and Redis/database quotas are likely first bottlenecks at 10x.

## Suggested next hardening tasks

1. Add rolling latency windows for `fastest` routing and provider-specific concurrency pools.
2. Add robust retry classification (retry only 429, 5xx and timeout; respect `Retry-After`).
3. Persist provider-native usage for every streaming/non-streaming response and reconcile estimated reservations on all failure paths.
4. Buffer schema-constrained streams and perform JSON validation/repair before emitting SSE.
5. Add Hindi/Devanagari digit normalization and PII tests; handle PII in tool arguments and split streamed output safely.
6. Add embedding-based blocked-topic similarity, cache eviction/index tuning and cache correctness tests.
7. Add eval dataset/results/run tables and a full four-way prompt-version × provider report; current `workers/eval_runner.py` is a starter runner.
8. Add shadow traffic, MCP server and sticky A/B routing if time permits.
9. Add migrations with Alembic, structured redacted logs, auth rotation, tenant-scoped admin roles, CI and integration tests.

## Walkthrough talking points

- **Hot path:** request authentication, limits, guardrails, cache and provider call; trace enqueue is best-effort and never awaited for persistence.
- **Circuit breaker:** repeated provider failures open the breaker; after cooldown one half-open probe is allowed; success closes it.
- **Cache safety:** team filter, strict threshold, scope fingerprint, exact identifier/number match, TTL, and no tool/PII caching.
- **10x traffic:** provider quotas and free hosting CPU first, then Redis command quota and database trace writes; validate with load tests.
