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
          teams / keys / policies / prompts / evals / experiments
          MCP analytics :8002 (authenticated, read-only tools)
                         \
                          +--> sampled shadow queue -> shadow worker
```

## What is implemented

- `POST /v1/chat/completions`: OpenAI-style request/response, SSE streaming, standard tool definitions/tool calls forwarded to providers.
- Per-team bearer keys stored as SHA-256 hashes; `auto` and unknown model names use the team's routing policy.
- Groq, Gemini OpenAI-compatible adapters, and deterministic mock provider.
- Cheapest, rolling-p50 fastest, and best-quality routing; transient retry/backoff, Redis circuit breaker, and request-scoped `X-Tomato-Chaos: fail-provider=<name>`.
- Per-team RPM enforcement and atomic Redis INR/token reservations based on estimated maximum request size, reconciled with provider usage.
- Phone, email, Aadhaar, and PAN redaction, including Devanagari digits; keyword and optional embedding-based blocked-topic policy.
- Exact Redis cache plus optional pgvector semantic cache. Team, prompt/context, route, parameters, and identifiers scope matches; tool and PII requests bypass cache.
- JSON-schema validation and one repair cycle. Schema-constrained streams are buffered and validated before SSE is emitted.
- Prompt registry with immutable versions and production promotion without redeployment.
- Redis Stream trace events and idempotent trace worker; dashboard p50/p95, error rate, spend, and cache metrics.
- Persisted evaluation datasets/runs/results, sticky weighted A/B experiments, feedback, and sampled tool-free shadow comparisons.
- Refund agent with `get_order`, `check_refund_policy`, `issue_refund`, `escalate`; policy is enforced in code and refund issuance is idempotent. Eligible refunds above ₹2,000 create a durable approval request and the customer chat waits for an authorized reviewer. Review requests in the admin UI under **Refund approvals**. The chat wait limit defaults to 600 seconds (`REFUND_APPROVAL_WAIT_SECONDS`); if it expires, the request remains pending and can still be decided from the UI. Refunds of exactly ₹2,000 or less do not require approval.
- Streamlit team/key/budget/policy, prompt promotion, and experiment admin UI.
- Authenticated HTTP MCP analytics tools for top team spend, error rate,
  and cache hit rate.

## Important implementation limits to disclose

Provider prices are illustrative INR estimates and must be updated from provider documentation. Budget reservations use conservative estimated output limits and reconcile on provider usage; exact provider billing depends on provider usage reporting. Topic embeddings and semantic cache gracefully fall back when Gemini/pgvector are unavailable. Hindi PII covers Devanagari digit normalization with existing patterns and remains heuristic. A/B assignment is sticky when clients send `user` or `X-Tomato-Sticky-Key`; otherwise a request ID is used. Shadow execution is best effort and queued through Redis. Free hosting sleeps and has quotas, so it cannot guarantee high availability.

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
   Set a separate high-entropy `MCP_TOKEN` to protect the read-only MCP endpoint.
4. Start services:

   ```bash
   docker compose up --build
   ```

5. Check services:

   - Gateway: http://localhost:8000/health
   - Platform: http://localhost:8001/health
   - Swagger: http://localhost:8000/docs and http://localhost:8001/docs
   - Admin UI: http://localhost:8501
   - MCP Streamable HTTP endpoint: http://localhost:8002/mcp (Bearer `MCP_TOKEN`)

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

## MCP analytics tools

The MCP service exposes `top_spending_team`, `error_rate`, and `cache_stats`.
Each tool accepts an optional `day` argument in `YYYY-MM-DD` format and
defaults to yesterday. Connect an MCP client to `http://localhost:8002/mcp`
with `Authorization: Bearer $MCP_TOKEN`. The endpoint returns only aggregate
trace metrics and is read-only.

The Streamlit admin UI includes an **MCP client playground** for connecting,
listing tools, and calling them. Set `MCP_URL` to the MCP service's `/mcp`
endpoint and `MCP_TOKEN` in the UI environment or Streamlit secrets; never put
the token in source control. The playground only exposes the MCP service's
read-only analytics tools.

## Experiments and evaluations

Create an A/B experiment through `POST /api/experiments` using two variants
with provider and positive weight fields. Clients can make assignments sticky
by sending `X-Tomato-Sticky-Key` (or the OpenAI `user` field). Read variant
metrics at `/api/experiments/{id}/report`; post feedback to
`/api/experiments/{id}/feedback` with request ID, variant, and a 0–1 score.

Create a shadow experiment with a candidate provider and `sample_rate` between
0 and 1. Sampled tool-free requests are queued to Redis; the shadow worker
stores latency, cost, errors, and answer similarity without exposing candidate
answers. Use the same report endpoint for the aggregate.

To run the persisted four-way eval, set `EVAL_API_KEY` to a team key and run:

```bash
docker compose exec platform python -m workers.eval_runner
```

The runner creates the 20-case dataset and two immutable prompt versions when
needed, records each run/result in Postgres, and writes `eval_report.json` in
its working directory.

## Tests

```bash
python -m venv .venv
source .venv/bin/activate       # Windows: .venv\\Scripts\\activate
pip install -r requirements.txt
pytest -q
```

## Deployment using free tiers

- Create Neon PostgreSQL with pgvector enabled in or near Singapore. Use Neon’s direct connection string for startup advisory-lock compatibility; change its driver prefix to `postgresql+psycopg://` and preserve the query parameters, including `sslmode=require`.
- Create Upstash Redis in or near Singapore and use its TLS TCP connection string (`rediss://...`) for `REDIS_URL`. Do not use the Upstash REST URL/token; this app needs Redis protocol features including Streams and scripts.
- Deploy gateway and platform as separate Render web services from the same public repo and Dockerfile, with different start commands:
  - `uvicorn gateway.main:app --host 0.0.0.0 --port $PORT`
  - `uvicorn platform_service.main:app --host 0.0.0.0 --port $PORT`
- The Render platform service starts trace and shadow consumers as background threads with `RUN_INLINE_WORKERS=true`; Compose runs both workers as separate services.
- Deploy Streamlit Community Cloud with `ui/admin.py`, and set `PLATFORM_URL` and `ADMIN_TOKEN` secrets.
- `render.yaml` pins the gateway, platform, and MCP services to Render Singapore. Set all provider keys and data-service URLs as deployment secrets. Never commit `.env` or keys. The blueprint defaults `ENABLE_EVAL_HOOKS=false`; enable it temporarily only when the public evaluation hooks are needed, then turn it off again.
- Free Render web services sleep after inactivity and free plans may not provide durable background workers. Wake both services before a demo and keep the gateway warm during the judging window.

## Load test and engineering evidence

The Locust scenario sends concurrent SSE requests to the mock provider and
reports `gateway-overhead-estimate` by subtracting the provider duration
comment from client-observed stream time. Run 50 users with:

```bash
TEAM_API_KEY=YOUR_KEY locust -f locustfile.py --headless -u 50 -r 10 -t 5m --host http://localhost:8000
```

The timing is an estimate: it includes client/network overhead and subtracts
provider stream time measured in the gateway. Run it on the machine used for
development, record CPU/RAM, and publish the actual p95. No benchmark was run
for this update, so no performance number is claimed. A free cloud instance
is unlikely to meet the 50 ms p95 target. Provider rate limits and Redis/
database quotas are likely first bottlenecks at 10x.

## Remaining operational checks

1. Run the complete test suite and integration checks with Python 3.11+ and Docker.
2. Verify real Groq/Gemini streaming, tools, chaos fallback, provider usage, and quota behavior.
3. Run the 50-stream Locust test and publish machine specs and measured p95; do not infer or invent results.
4. Deploy from `render.yaml`, set all `sync:false` secrets, and verify health, MCP auth, eval hooks, and inline workers.
5. Run A/B and shadow experiments against the deployed service and retain their reports.
6. Add Alembic migrations, tenant-scoped admin roles, and CI before production use.

## Walkthrough talking points

- **Hot path:** request authentication, limits, guardrails, cache and provider call; trace enqueue is best-effort and never awaited for persistence.
- **Circuit breaker:** repeated provider failures open the breaker; after cooldown one half-open probe is allowed; success closes it.
- **Cache safety:** team filter, strict threshold, scope fingerprint, exact identifier/number match, TTL, and no tool/PII caching.
- **10x traffic:** provider quotas and free hosting CPU first, then Redis command quota and database trace writes; validate with load tests.
