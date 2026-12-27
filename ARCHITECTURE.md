# Tomato AI Platform — Architecture

## Design goals

Tomato puts one OpenAI-compatible boundary between product teams and LLM providers. The gateway owns hot-path identity, limits, guardrails, cache, routing, fallback, and response handling. The platform API owns administrative state. Trace and shadow work is queued so persistence does not have to finish before a normal gateway response is returned.

## System context

```mermaid
flowchart LR
    Teams[Product teams] --> Gateway[Gateway /v1/chat/completions]
    Agent[Refund agent] --> Gateway
    UI[Streamlit Admin UI] --> Platform[Platform API]
    UI --> Gateway
    UI --> MCP[MCP analytics]
    Platform --> DB[(PostgreSQL + pgvector)]
    Gateway --> DB
    Gateway --> Redis[(Redis)]
    Gateway --> Providers[Groq / Gemini / mock]
    Gateway -. async trace event .-> Redis
    Gateway -. sampled shadow event .-> Redis
    Redis --> TraceWorker[Trace worker]
    Redis --> ShadowWorker[Shadow worker]
    TraceWorker --> DB
    ShadowWorker --> Providers
    ShadowWorker --> DB
    MCP --> DB
    Eval[Eval runner] --> Gateway
    Eval --> DB
```

## Service responsibilities

### Gateway (`gateway/main.py`)

`POST /v1/chat/completions` is the data-plane API. It authenticates a team key, loads team policy and limits, resolves a prompt if requested, redacts PII, applies blocked-topic rules, checks exact/semantic cache, reserves budget, selects providers, invokes an adapter, validates structured output if requested, reconciles usage/cost, and emits trace/shadow events.

The endpoint supports OpenAI-style chat messages, SSE (`stream: true`), and tool definitions/tool-call responses. Model `auto` or an unknown model uses the team's route policy. Explicit provider names support targeted checks. `X-Tomato-Chaos: fail-provider=<name>` excludes a named provider for the request.

### Platform/control plane (`platform_service/main.py`)

The API owns teams, API keys, budgets, policies, prompts and promotion, dashboard data, eval runs/results, A/B and shadow experiments, refund approvals, and connectivity diagnostics. Admin routes use `ADMIN_TOKEN`, except the two optional evaluator hooks.

The Admin UI eval endpoint queues a background run with a supplied team key. The key is not saved to application tables. The built-in comparison is two prompt versions × Groq/Gemini × 20 cases (up to 80 model calls); provider quota and team limits still apply.

### Admin UI (`ui/admin.py`)

Streamlit calls the platform API with an admin token and the gateway with a user-supplied team key. It includes team/key/policy controls, Gateway playground, refund workflow, prompt registry, evaluation results, A/B/shadow reports, and an MCP client playground. The refund simulator exercises deterministic policy and approval logic; it is not the full LLM agent conversation loop.

### Reference refund agent (`agent/refund_agent.py`)

The CLI agent sends model requests through the gateway and exposes `get_order`, `check_refund_policy`, `issue_refund`, and `escalate` tools against mock orders. Policy is enforced in deterministic code. Refunds above ₹2,000 that pass the delivery and seven-day checks create a durable approval row; the CLI agent waits up to its configured deadline for a human decision. Non-delivered or out-of-window orders are rejected before human approval.

### Workers and MCP

- The gateway queues trace events to Redis Streams without waiting on Postgres persistence.
- The trace worker reads events and persists idempotent request traces.
- Sampled shadow requests go to a separate stream. The shadow worker calls the candidate provider and stores candidate metrics without returning its answer to the user.
- Compose runs workers separately. Render configuration starts the worker loops inline with the platform service.
- The Streamable HTTP MCP server exposes read-only aggregate tools for top team spend, error rate, and cache stats. `MCP_TOKEN` protects the endpoint; `MCP_ALLOWED_HOSTS` constrains accepted hosts.

## Gateway request flow

```mermaid
sequenceDiagram
    participant Client
    participant Gateway
    participant Redis
    participant Provider as Groq/Gemini/mock
    participant Worker as Trace worker
    participant DB as PostgreSQL
    Client->>Gateway: POST completion + Bearer team key
    Gateway->>Gateway: authenticate, validate, RPM check
    Gateway->>Gateway: prompt, PII, topic policy
    Gateway->>Redis: cache lookup and budget reservation
    Gateway->>DB: optional scoped semantic lookup
    alt Cache hit
        Gateway-->>Client: OpenAI completion
        Gateway-)Redis: enqueue cache-hit trace
    else Cache miss
        Gateway->>Gateway: order providers by team policy
        loop Retry/fallback as needed
            Gateway->>Provider: completion request
            Provider-->>Gateway: completion, stream, tools, usage
        end
        Gateway->>Gateway: schema validation/repair and usage reconciliation
        Gateway-->>Client: completion or SSE
        Gateway-)Redis: enqueue trace and optional shadow event
        Redis-->>Worker: consumer group event
        Worker->>DB: idempotent trace persistence
    end
```

Trace writes are best-effort and off the response path. Dashboard values use persisted traces and can lag live requests. Queue/worker failure can delay or lose observability depending on Redis and worker state.

## Routing and resilience

Team policies order providers as `cheapest`, `fastest` (rolling latency observations), or `best_quality`. Calls retry transient failures with bounded attempts/backoff. If a provider is unavailable or excluded by the chaos header, the gateway tries the next eligible provider. A Redis-backed circuit breaker suppresses repeatedly failing providers for a cooldown.

Streaming fallback is possible before any response bytes are emitted. Once SSE output begins, switching providers could produce a mixed response, so the active stream is finalized as an error instead. Live deployed behavior for 429, 5xx, timeout, and breaker recovery still needs acceptance testing.

## Budgets, rate limits, and usage

Team keys are generated once and stored as hashes. The gateway authenticates a key to a team. Redis enforces RPM and atomic budget/token reservations. It estimates request capacity before a provider call and reconciles the reservation with provider-reported usage when available. INR provider prices are configured estimates, not authoritative billing data.

## Cache and privacy boundaries

The exact cache uses Redis and a TTL. Semantic cache uses pgvector embeddings and requires both team ID and a request-scope hash. Scope includes prompt/context/settings and identifiers to reduce cross-context reuse. The gateway restricts or bypasses caching for PII-mapped, tool, schema, and evaluation/experiment requests as implemented.

PII redaction runs before provider calls and trace generation. Patterns cover phone, email, Aadhaar, and PAN, with Devanagari digit normalization. Placeholder restoration for user-facing output is request-local. This is heuristic detection, not a complete privacy/compliance control.

Blocked-topic checks use team phrases and optional embedding similarity. Embedding/topic checks may fail open if the embedding service is unavailable. JSON-schema output is validated with one repair attempt. Schema streams are buffered and validated before SSE output.

## Prompts, evaluations, and experiments

Prompt names contain immutable numbered versions and a production pointer. Promotion changes that pointer without code deployment. Gateway requests can pass `prompt_name`, `prompt_version`, and `prompt_variables`.

The eval runner uses the gateway and persists run/case metrics including accuracy, latency, tokens, and estimated cost. The built-in comparison is v1/v2 across Groq/Gemini. It is an evaluation path, not a durable job orchestration system.

A/B uses sticky variant assignment based on team/user/request identity. Reports aggregate traces and optional feedback. Shadow experiments sample eligible tool-free traffic, enqueue a candidate request, and compare outcomes without affecting the user response. Shadow work is best-effort and depends on its worker.

## Data stores

PostgreSQL stores teams, hashed API keys, prompt versions, traces, experiments/feedback, evaluation data/results, shadow results, orders, and refund approvals. pgvector stores semantic embeddings. Redis stores exact cache entries, RPM/budget state, breaker state, and stream events. Application tables should not contain provider secrets or plaintext team keys.

Schema setup currently uses application initialization; a migration framework is not documented here. Production schema evolution needs a migration strategy before sustained production use.

## Deployment and configuration

Render defines gateway, platform, and MCP Docker web services in Singapore. Streamlit Community Cloud deploys `ui/admin.py` separately. PostgreSQL and Redis are external services configured by secrets. Docker Compose runs local PostgreSQL/pgvector, Redis, gateway, platform, separate trace/shadow workers, MCP, and UI.

| Variable | Purpose |
| --- | --- |
| `DATABASE_URL` | SQLAlchemy database URL; Postgres uses `postgresql+psycopg://...` |
| `REDIS_URL` | Redis protocol URL; hosted Upstash uses TLS `rediss://...` |
| `GROQ_API_KEY`, `GEMINI_API_KEY` | Provider credentials |
| `GROQ_MODEL`, `GEMINI_MODEL` | Provider model names |
| `GATEWAY_URL`, `PLATFORM_URL` | Service/UI base URLs |
| `ADMIN_TOKEN`, `MCP_TOKEN` | Admin and MCP bearer credentials |
| `ENABLE_EVAL_HOOKS` | Public evaluator hook switch; default false |
| `CACHE_TTL_SECONDS`, `CACHE_SIMILARITY_THRESHOLD` | Cache expiry and semantic similarity threshold |
| `RUN_INLINE_WORKERS` | Start trace/shadow loops in platform process |
| `REFUND_APPROVAL_WAIT_SECONDS` | Max CLI customer approval wait; default 600 seconds |

Do not place secret values in source, screenshots, or documentation. Render Free services can sleep; allow a few minutes for startup and retry the first request after waiting.

## Capacity and unverified claims

Likely scale bottlenecks include provider quotas, Redis throughput, database connection limits, synchronous provider latency, and colocating workers with a free platform process. Queue-based decoupling does not provide high availability or guaranteed delivery on free tiers.

The repository has a Locust 50-user streaming scenario, but no measured p95 is recorded. Do not claim the under-50-ms gateway overhead target without measuring it on specified hardware/configuration. Live provider acceptance, quota/accounting, chaos fallback, full agent approval conversation, and hosted MCP/UI behavior should be recorded as explicit evidence.
