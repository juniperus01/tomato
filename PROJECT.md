# Tomato --- Project Status

*Last updated: 2026-12-25*

> Living project handoff document. Update this file whenever
> implementation decisions, tests, bugs, or milestone status change.
> Status labels distinguish tested behavior from code inspection and
> assumptions.

## 1. Project objective

Tomato is an internal LLM platform intended to give multiple product
teams a single, OpenAI-compatible interface for accessing LLM providers.

The platform is designed to address: - Unpredictable LLM spend across
teams. - Provider outages affecting customer-facing applications. -
Unclear prompt versions and inconsistent evaluation. - Sensitive
information, including phone numbers, leaking into logs. - Fragmented
provider integrations and duplicated infrastructure across product
teams.

The reference application is a refund-resolution agent. It should call
LLMs only through the Tomato gateway.

## 2. Target architecture

### Gateway data plane

-   OpenAI-compatible `POST /v1/chat/completions`.
-   Streaming responses (SSE) and tool-call support.
-   Provider adapters for Groq and Gemini, with a mock provider for
    tests.
-   Per-team API-key authentication.
-   Team-based routing, retries, fallbacks, circuit breakers, budgets,
    rate limits, cache, and guardrails.
-   Switch providers during streaming only before the first response
    token is sent.

### Control plane

-   Team and API-key management.
-   Budgets, RPM/token limits, routing policies.
-   Prompt registry and evaluation hooks.
-   Admin UI and evaluation endpoints.

### Async trace pipeline

-   Gateway emits trace events to Redis Streams.
-   Background worker persists events to PostgreSQL.
-   Request path should not wait for trace persistence.
-   Events should be idempotent by request ID.

### Evaluation and reference application

-   Background evaluation runner for comparing prompt versions/models.
-   Refund-resolution reference agent calls providers through the
    gateway only.

## 3. Technologies and services

  -----------------------------------------------------------------------
  Area                    Technology / service    Current use
  ----------------------- ----------------------- -----------------------
  API/gateway             Python, FastAPI,        Gateway and platform
                          Uvicorn                 APIs

  LLM provider            Groq                    Real provider adapter;
                                                  tested

  LLM provider            Google Gemini           Adapter configured;
                                                  native API tested;
                                                  gateway validation
                                                  incomplete

  Test provider           Mock                    Deterministic response
                                                  echoing user input

  Database                PostgreSQL              Teams, usage, semantic
                                                  cache, traces

  Vector search           pgvector                Semantic cache
                                                  embeddings

  Cache / limits / queue  Redis                   Exact cache, budget/RPM
                                                  counters,
                                                  circuit-breaker state,
                                                  intended trace stream

  Containers              Docker Compose          Local multi-service
                                                  development

  Admin UI                Streamlit               Admin interface

  Load testing            Locust                  Load-test harness
                                                  present

  Tests                   pytest                  Gateway contract and
                                                  guardrail test files
                                                  present

  Configuration           `.env` + shared         Local environment
                          settings                configuration
  -----------------------------------------------------------------------

Local Docker service names include `gateway`, `platform`, `admin`,
`postgres`, `redis`, and `trace-worker`. Gateway is exposed on port
8000, platform on 8001, and admin UI on 8501.

Never commit `.env` or expose provider API keys, admin tokens, or team
API keys.

## 4. Current folder structure

Known project files from prior inspection (not a guaranteed exhaustive
tree):

``` text
tomato/
├── agent/
│   ├── refund_agent.py
│   └── seed_orders.py
├── gateway/
│   ├── billing.py
│   ├── cache.py
│   ├── main.py
│   ├── providers.py
│   ├── resilience.py
│   ├── router.py
│   └── semantic_cache.py
├── platform_service/
│   └── main.py
├── shared/
│   ├── config.py
│   ├── db.py
│   ├── guardrails.py
│   ├── models.py
│   ├── redis_client.py
│   └── security.py
├── tests/
│   ├── test_gateway_contract.py
│   └── test_guardrails.py
├── ui/
│   └── admin.py
├── workers/
│   ├── eval_runner.py
│   └── trace_worker.py
├── mcp_server/
│   └── server.py
├── locustfile.py
├── docker-compose.yml
├── requirements.txt
└── .env                 # local secrets; do not commit
```

Confirm the actual tree with `find . -maxdepth 3 -type f` when updating
this section. Some project files may have been added or renamed since
the last inspection.

## 5. Implemented features and test evidence

Status definitions: - **PASS --- tested:** behavior was exercised and
the observed result matched expectations. - **PARTIAL --- code inspected
/ limited test:** implementation exists or a narrower test passed, but
acceptance criteria are not fully proven. - **PENDING --- not tested:**
no reliable test evidence yet. - **ISSUE --- known discrepancy or
failure:** requires investigation.

### M1 --- Gateway and test hooks

  ----------------------------------------------------------------------------
  Feature                      Status                  Evidence / remaining
                                                       work
  ---------------------------- ----------------------- -----------------------
  OpenAI-compatible            PASS                    Requests sent through
  chat-completions endpoint                            local gateway.

  Groq adapter                 PASS                    Non-streaming and
                                                       streaming requests
                                                       succeeded.

  Gemini adapter               PARTIAL                 Native Gemini REST call
                                                       succeeded with
                                                       configured model;
                                                       gateway-level
                                                       validation and tool
                                                       calls remain. Earlier
                                                       Gemini quota/overload
                                                       errors occurred.

  Mock provider                PASS                    Mock returns
                                                       deterministic echo
                                                       response.

  SSE streaming                PASS                    Groq stream produced
                                                       content deltas, usage,
                                                       and `[DONE]`.

  Tool-call                    PARTIAL                 Groq generated a tool
  generation/pass-through                              call; actual tool
                                                       execution loop not
                                                       verified.

  Hashed per-team API keys     PARTIAL                 Authentication exists
                                                       in code;
                                                       hashing/storage
                                                       behavior not
                                                       independently tested in
                                                       this test sequence.

  Eval hooks                   PENDING                 Must verify behind
  (`POST /api/eval/team`,                              `ENABLE_EVAL_HOOKS`.
  `GET /api/eval/providers`)                           

  Render deployment            PENDING                 No deployed URL
                                                       acceptance test yet.
  ----------------------------------------------------------------------------

**M1 acceptance criterion not met:** OpenAI SDK must stream and call a
tool on both providers through the deployed URL.

### M2 --- Routing and resilience

  --------------------------------------------------------------------------------------
  Feature                 Status                  Evidence / remaining work
  ----------------------- ----------------------- --------------------------------------
  Cheapest routing        PARTIAL                 Router code inspected; full policy
                                                  matrix not tested.

  Fastest using rolling   PARTIAL                 Added a Redis-backed ten-minute
  p50                                             successful-response window with a
                                                  minimum of five samples. Syntax
                                                  checked; routing behavior and live
                                                  Redis operation not yet exercised.

  Best-quality routing    PARTIAL                 Quality-score ordering exists in
                                                  router code; behavior not fully
                                                  tested.

  Unknown model / `auto`  PARTIAL                 Routing code exists; complete policy
  follows team policy                             test not recorded.

  Retry with backoff and  PARTIAL                 `call_with_retry` inspected; failure
  jitter                                          scenarios not exhaustively tested.

  Redis circuit breaker   PARTIAL                 Closed/open/half-open logic inspected;
                                                  full lifecycle not tested.

  Chaos header            PASS (limited)          `X-Tomato-Chaos: fail-provider=groq`
                                                  skipped Groq for that request.

  Chaos does not alter    PASS                    Redis breaker hashes remained empty
  shared breaker state                            after chaos test.

  Real-provider fallback  PENDING                 Chaos test fell through to mock; it
  in both directions                              did not prove Groq→Gemini or
                                                  Gemini→Groq success.

  Switch only before      PARTIAL                 Code inspected; failure timing cases
  first streamed token                            not exhaustively tested.
  --------------------------------------------------------------------------------------

Implementation note: `gateway/router.py` orders real providers using
price, quality, or recent rolling p50 for `fastest`. Providers without
five latency samples retain the initial preference order. Mock remains a
last-resort fallback and should not win solely because its price is zero.

### M3 --- Budgets and limits

  -----------------------------------------------------------------------
  Feature                 Status                  Evidence / remaining
                                                  work
  ----------------------- ----------------------- -----------------------
  Atomic Redis            PARTIAL                 Lua reservation code
  reservation script                              inspected.

  RPM enforcement         PASS                    Sequential mock test:
                                                  first 29 requests
                                                  returned HTTP 200 and
                                                  requests 30--35
                                                  returned HTTP 429.
                                                  Earlier requests in the
                                                  same minute contributed
                                                  to the counter.

  Token budget            PENDING                 Not independently
  enforcement                                     tested.

  Rupee budget            PENDING                 Not independently
  enforcement                                     tested.

  Reservation and         PARTIAL                 Success-path
  reconciliation                                  reconciliation
                                                  inspected;
                                                  failure/interruption
                                                  paths need review.

  Parallel overspend      PENDING                 Concurrent load test
  prevention                                      not run.

  Redis/PostgreSQL        ISSUE                   Observed counters
  counter consistency                             differ; see Known bugs.

  429 body names the      PENDING                 Not verified.
  limit                                           

  `Retry-After` header    PENDING                 Not verified.
  -----------------------------------------------------------------------

### M4 --- Semantic cache

  ----------------------------------------------------------------------------------
  Feature                            Status                  Evidence / remaining
                                                             work
  ---------------------------------- ----------------------- -----------------------
  pgvector-backed semantic cache     PASS                    PostgreSQL
                                                             semantic-cache rows
                                                             verified.

  Configurable similarity threshold  PARTIAL                 Setting and code
                                                             inspected;
                                                             threshold-boundary
                                                             behavior not tested.

  Paraphrase cache hit               PASS                    A differently worded
                                                             Tomato-description
                                                             prompt returned
                                                             response ID
                                                             `semantic-cache` and
                                                             the earlier answer.

  Team isolation                     PARTIAL                 Team filter exists in
                                                             code; cross-team miss
                                                             test pending.

  TTL                                PARTIAL                 TTL logic inspected;
                                                             expiry behavior
                                                             pending.

  Exact route/system                 PARTIAL                 Scope construction
  prompt/version/parameters/schema                           inspected; each
  matching                                                   required dimension not
                                                             independently tested.

  Earlier messages and IDs/numbers   PENDING                 Different order ID and
  must match                                                 context tests pending.

  Exclude tool calls and PII         PARTIAL                 Eligibility logic
                                                             inspected; dedicated
                                                             negative tests pending.

  Hit-rate reporting                 PENDING                 Not verified.
  ----------------------------------------------------------------------------------

Architecture note: exact cache uses Redis (`gateway/cache.py`); semantic
cache uses PostgreSQL/pgvector (`gateway/semantic_cache.py`). Semantic
cache lookup is team-scoped and uses a configurable similarity
threshold. Requests containing redacted PII are excluded from cache
eligibility in the inspected gateway path.

### M5 --- Guardrails

  ---------------------------------------------------------------------------
  Feature                   Status                  Evidence / remaining work
  ------------------------- ----------------------- -------------------------
  Phone/email/Aadhaar/PAN   PARTIAL                 Existing patterns now
  regex patterns                                    normalize Devanagari
                                                    digits; functional cases
                                                    have not yet run.

  Redact before provider    PARTIAL                 Gateway replaces message
  invocation                                        content with placeholders
                                                    before routing; mock echo
                                                    is consistent with
                                                    masking, but provider
                                                    input has not been
                                                    independently captured.

  Restore PII in            PASS (code inspection)  `restore()` called on
  non-streaming response                            assistant content after
                                                    provider response.

  Restore PII in streaming  PASS (code inspection)  `restore()` called on
  response                                          content deltas.

  Placeholder map           PARTIAL                 Local mapping
  request-local                                     implementation inspected;
                                                    persistence/log exclusion
                                                    not proven.

  PII split across streamed PARTIAL                 Requests containing
  chunks                                            redacted input are buffered
                                                    before SSE so placeholders
                                                    across provider chunks can
                                                    be restored. Provider-origin
                                                    PII and runtime behavior
                                                    remain unverified.

  No raw PII in logs/traces PENDING                 Must inspect log/trace
                                                    payload construction and
                                                    verify with safe dummy
                                                    values.

  Keyword topic blocking    PARTIAL                 `blocked()`
                                                    implementation inspected;
                                                    functional test pending.

  Embedding-similarity      PENDING                 Not verified.
  topic blocking                                    

  JSON schema validation    PENDING                 Not verified.
  and one repair                                    

  Buffer schema-constrained PARTIAL                 Requests with a JSON schema
  streams                                            and `stream: true` now use
                                                     the validated/repair path
                                                     before emitting SSE. Runtime
                                                     protocol verification pending.
  ---------------------------------------------------------------------------

Most recent test in progress: send a mock request containing the
configured blocked topic (the example used cryptocurrency) and verify
that the gateway rejects it before provider invocation. First confirm
that the team's `blocked_topics` actually includes that topic; otherwise
a non-blocked response proves nothing.

### M7 --- Traces and dashboard

  ---------------------------------------------------------------------------
  Feature                     Status                  Evidence / remaining
                                                      work
  --------------------------- ----------------------- -----------------------
  Trace event generation      PARTIAL                 Gateway trace
                                                      helper/code exists.

  Redis Stream delivery       PENDING                 Not tested end-to-end.

  Background trace worker     PENDING                 Worker
                                                      failure-isolation test
                                                      pending.

  PostgreSQL trace            PARTIAL                 Database exists; full
  persistence                                         event path/idempotency
                                                      not proven.

  Idempotency by request ID   PENDING                 Not tested.

  Dashboard                   PENDING                 Not tested.
  p50/p95/error/spend/cache                           
  metrics                                             

  Stopping worker does not    PENDING                 Critical acceptance
  affect requests                                     test pending.
  ---------------------------------------------------------------------------

## 6. Known bugs, discrepancies, and risks

1.  **Redis/PostgreSQL usage counters disagree.** At the time of the
    recorded check:
    -   Team 1: Redis `tokens:1 = 838`, PostgreSQL `tokens_used = 680`;
        Redis spend `0.00007428`, PostgreSQL spend approximately
        `0.00006326`.
    -   Team 2: Redis `tokens:2 = 2047`, PostgreSQL
        `tokens_used = 1057`; Redis spend `0.0001441`, PostgreSQL spend
        approximately `0.0000714`.
    -   Likely investigation areas: reservation estimates not fully
        reconciled on interrupted/failed requests, duplicate or missing
        reconciliation, sequential Redis/Postgres writes, and
        differences in what each counter represents. Root cause is not
        established. Do not silently reset counters or change billing
        logic before tracing one request end-to-end.
2.  **Fastest routing is not rolling-p50 routing yet.** The inspected
    router uses static ordering for `fastest`.
3.  **Gemini free-tier quota/availability.** Earlier calls returned
    overload/503 and a 429 indicating free-tier daily quota exhaustion.
    A native REST call later succeeded for `gemini-3.5-flash`; avoid
    unnecessary provider calls and distinguish quota errors from
    integration defects.
4.  **Chaos fallback test did not prove real-provider-to-real-provider
    fallback.** Mock was selected after Groq was skipped.
5.  **Half-open breaker lifecycle is not proven.** Probe-lock TTL and
    cooldown behavior should be tested.
6.  **PII logging safety is not proven.** Code-level
    redaction/restoration is not enough to claim no raw PII appears in
    every log or trace.
7.  **Streaming PII edge cases are not proven.** Test chunk boundaries
    and restoration behavior without logging real sensitive data.

## 7. Important implementation decisions

-   Keep the gateway OpenAI-compatible so teams can use standard OpenAI
    SDK clients with Tomato's base URL.
-   All reference-app LLM calls must go through the gateway; do not call
    providers directly from the refund agent.
-   Use Groq and Gemini as real providers; retain mock as a
    deterministic test provider and last-resort development fallback.
-   Mock must not win routing simply because its price is zero.
-   Use Redis for exact response cache, atomic limits/reservations,
    breaker state, and asynchronous trace transport.
-   Use PostgreSQL/pgvector for semantic cache and durable relational
    data.
-   Semantic cache is team-scoped. Requests with PII redactions and tool
    interactions should not be cached.
-   Do not switch providers after the first streamed token has been sent
    to the client.
-   Chaos header failure is request-scoped and must not mutate shared
    circuit-breaker state.
-   Treat provider quota exhaustion separately from transient 429s.
    Current code uses a conservative 24-hour quota cooldown; this is an
    implementation heuristic, not a guaranteed provider quota-reset
    time.
-   Keep PII placeholder mappings in request memory only and restore
    only in the response path where required.
-   Avoid broad code rewrites during testing. Inspect current
    implementation, run one focused test, record evidence, then make the
    smallest necessary fix.
-   Keep secrets in `.env`; redact them from terminal output and never
    paste them into chat.

## 8. Pending task checklist

### Immediate --- continue current test sequence

-   [ ] Confirm team blocked-topic configuration.
-   [ ] Run keyword topic-block test and verify provider is not called.
-   [ ] Verify redacted payload at the provider boundary using safe
    instrumentation or a test double (do not log raw PII).
-   [ ] Check logs and trace events for placeholder-only content.
-   [ ] Test phone, Aadhaar, and PAN redaction with dummy values.
-   [ ] Test streaming PII behavior, including split chunks.

### Finish guardrails and cache

-   [ ] Test embedding-based topic blocking.
-   [ ] Test JSON schema validation and exactly one repair attempt.
-   [ ] Test schema-constrained stream buffering.
-   [ ] Test semantic cache miss for a different order ID/number.
-   [ ] Test semantic cache miss across teams.
-   [ ] Test TTL expiry and threshold boundary.
-   [ ] Verify cache exclusions for PII and tool calls.
-   [ ] Verify cache hit-rate metric.

### Finish routing and resilience

-   [ ] Implement/verify rolling p50 latency for `fastest`.
-   [ ] Test each team routing policy and unknown model/`auto`.
-   [ ] Test transient 429, 5xx, and timeout retry/backoff/jitter.
-   [ ] Test breaker closed → open → half-open → closed lifecycle.
-   [ ] Test real Groq↔Gemini fallback in both directions using chaos
    header.
-   [ ] Test stream failure before first token versus after first token.

### Finish budgets and limits

-   [ ] Trace a single request through reservation, provider usage,
    Redis reconciliation, and PostgreSQL update.
-   [ ] Explain and fix Redis/PostgreSQL counter discrepancy.
-   [ ] Test token and rupee budget rejection independently.
-   [ ] Run concurrent requests to test atomic no-overspend behavior.
-   [ ] Verify 429 body identifies the exhausted limit and includes
    `Retry-After` where appropriate.

### Finish traces, gateway hooks, and deployment

-   [ ] Stop trace worker and verify gateway latency/success is
    unaffected.
-   [ ] Verify Redis Stream delivery, Postgres persistence, and
    request-ID idempotency.
-   [ ] Verify dashboard metrics: p50, p95, error rate, spend by team,
    cache hit rate.
-   [ ] Test eval hooks when enabled and disabled.
-   [ ] Test OpenAI SDK streaming and tool calls on both providers.
-   [ ] Deploy to Render and repeat acceptance tests against deployed
    URL.
-   [ ] Run project test suite and record exact command/output.

## 9. Working protocol for future updates

### 2026-12-25 implementation update

- Added `gateway/latency.py`: Redis sorted-set samples, ten-minute expiry
  window, maximum 200 samples per provider, and a minimum of five samples
  before the median influences routing.
- `gateway/router.py` now orders healthy real providers by that median
  for the `fastest` policy, retaining initial order for providers without
  enough observations.
- Non-streaming successful provider calls and successfully completed
  streams record latency. Redis failures are ignored by the metric path.
- `shared/guardrails.py` normalizes Devanagari digits for existing phone,
  Aadhaar and PAN patterns while preserving original text in the
  request-local restoration map.
- JSON-schema requests with `stream: true` now pass through validation and
  repair before their validated result is emitted as SSE.
- Requests containing redacted input are buffered before SSE and restore
  placeholders in both message content and tool-call arguments. Redaction
  tokens are unique across messages.
- Provider failure paths now enqueue error trace events, allowing the MCP
  error-rate tool to report gateway failures.
- Added an authenticated HTTP MCP service with read-only daily
  `top_spending_team`, `error_rate`, and `cache_stats` tools. Its auth and
  health routes passed tests and the Compose health check.
- The Locust scenario now exercises 50-user-compatible SSE requests and
  reports an estimated gateway-overhead metric by subtracting a provider
  duration SSE comment. It has not been run, so G2 numbers remain pending.
- `workers/eval_runner.py` uses 20 labeled cases, registered immutable
  prompt versions, and persists four eval runs/results with accuracy,
  latency and estimated cost. Real provider results remain unrun.
- Added persistent experiment definitions, weighted sticky A/B assignment,
  feedback, a Redis-backed sampled shadow queue, a shadow worker and
  aggregate reports. These code paths have basic integration coverage; a
  full shadow worker report is still pending.
- Added `.dockerignore` so `.env` and local secrets are excluded from image
  build contexts. The previous image was built before this ignore file; do
  not publish it.
- `docker compose build` completed successfully. The full Compose services
  started, and gateway/platform/MCP health endpoints returned healthy.
- Exact test command: `docker compose run --rm gateway pytest -q` — 16
  passed. This ran locally in the Python 3.11 container with Postgres and
  Redis. Real Groq/Gemini calls, 50-stream load results, and Render checks
  were not run.
- The attached PDF and repository `build-plan.txt` were read as the
  checkpoint source. Provider credentials from the local environment were
  exposed in a Compose config tool output during this work; rotate both
  provider keys before any further use or deployment.

When a test is run, update this document with: - Date and exact test
command or scenario. - Expected result and observed result. - PASS /
PARTIAL / FAIL / NOT RUN. - Relevant code paths and any follow-up
issue. - Whether the result was tested locally or on the deployed
environment.

Do not mark a milestone complete merely because code exists. Mark it
complete only when its stated "Done when" acceptance criterion has been
demonstrated.
