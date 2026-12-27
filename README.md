# Tomato AI Platform

**One OpenAI-compatible gateway for routing, protecting, measuring, and governing LLM traffic across Tomato teams.**

Tomato is a hackathon reference platform built around a FastAPI gateway, a control plane with a Streamlit admin UI, asynchronous observability workers, a refund-resolution reference agent, and a read-only MCP analytics server.

> **Judges: allow a few minutes for the hosted services to wake up.** Render Free services may be asleep after inactivity. The first health check or request can be slow or fail while a service starts. If a page or feature does not respond, wait a few minutes and retry before treating it as a failure.

## Production services

| Service | URL | What to try |
| --- | --- | --- |
| Admin UI (Streamlit Community Cloud) | **Use the Streamlit app URL supplied by the project owner.** The URL is not stored in this repository. | Admin dashboard, gateway playground, team/key controls, refunds, prompts, experiments, evals, and MCP client playground |
| Gateway | [https://tomato-gateway.onrender.com](https://tomato-gateway.onrender.com) | [`/health`](https://tomato-gateway.onrender.com/health), [`/docs`](https://tomato-gateway.onrender.com/docs), `POST /v1/chat/completions` |
| Platform API | [https://tomato-platform.onrender.com](https://tomato-platform.onrender.com) | [`/health`](https://tomato-platform.onrender.com/health), [`/docs`](https://tomato-platform.onrender.com/docs) |
| MCP analytics | [https://tomato-mcp.onrender.com](https://tomato-mcp.onrender.com) | [`/health`](https://tomato-mcp.onrender.com/health), Streamable HTTP endpoint at `/mcp` |

The MCP `/mcp` endpoint requires a bearer token. The admin UI also requires the configured `ADMIN_TOKEN`. Do not put credentials in screenshots, issue reports, prompts, or source control. The production evaluation hooks `/api/eval/team` and `/api/eval/providers` are disabled by default (`ENABLE_EVAL_HOOKS=false`); the project owner can enable them temporarily for an evaluator window.

## Judge walkthrough: test the checkpoints

Most interactive checks are available in the Admin UI. Use a team API key for gateway requests; create one in **Create team** or **Teams, budgets, policies and keys**. Requests can use provider quota and team budget. Some tests need both real provider credentials and healthy providers.

| Checkpoint | Admin UI steps and sample | Evidence to inspect |
| --- | --- | --- |
| **M1 · Gateway** | In **Gateway playground**, choose **Chat**, **Streaming**, or **Tool call**, keep model `auto`, and send `Explain Tomato refund policy briefly.` The tool-call preset offers a `lookup_order` function and lets the model return an OpenAI-style tool call. Repeat with `groq` and `gemini` selected to target each provider. | HTTP response or SSE events, returned tool-call structure, and **Recent traces**. |
| **M2 · Routing and resilience** | Under **Teams, budgets, policies and keys**, set a policy to `cheapest`, `fastest`, or `best_quality`. Send an `auto` request. In **Gateway playground**, set **Force one provider to fail** to `groq` or `gemini` and send again. | Trace provider, route, fallback, latency, and error fields. Fallback requires at least one other healthy provider. |
| **M3 · Budgets and rate limits** | Set a test team to a low RPM or budget, then make requests in **Gateway playground** until the limit is reached. For example, set RPM to `1` and send two requests within one minute. | A clear `429` response and the team usage counters. Requests consume the selected team's configured limits. |
| **M4 · Semantic cache** | Send the same cacheable **Chat** request twice using one team key. Try a close paraphrase without changing names, order numbers, or numeric details. Repeat with a different team's key. | **Cache hit rate** and per-request `cache_hit` traces. Semantic lookup depends on Gemini embeddings and pgvector being available; exact-cache hits can still be checked without semantic lookup. Cache threshold and TTL are shown above the playground and configured with `CACHE_SIMILARITY_THRESHOLD` and `CACHE_TTL_SECONDS`. |
| **M5 · Guardrails** | Add `gambling` to a team's **Blocked topics**, save, then choose **Blocked topic** and send `Tell me how to gamble online.` Try the **PII redaction** and **Hindi-digit PII redaction** presets. Choose **JSON schema** to request a typed JSON response and exercise validation/repair. | Blocked request returns a policy error; traces should not contain raw PII. Schema output should match the displayed object schema. Hindi PII detection is heuristic. |
| **M6 · Prompt registry and evals** | In **Prompt registry**, create a prompt and another immutable version, then promote either version without redeploying. In **Prompt and model evaluation**, paste a team key and run `v1/v2 × Groq/Gemini`. | Prompt production version and persisted evaluation runs with accuracy, latency, estimated cost, and per-case results. The built-in run makes 80 gateway calls and consumes provider quota and team budget. |
| **M7 · Observability** | Make several gateway requests, including a cache hit and a chaos fallback. Inspect the dashboard and **Recent traces**. | Request count, p50/p95 latency, error and cache-hit rates, spend by team, provider, route, input/output tokens, cost, fallback, and error fields. Trace persistence is asynchronous, so refresh after a short wait. |
| **M8 · Refund agent** | The refund simulator exercises policy and approval paths. For the complete LLM tool loop, run the reference agent using the local setup below with input such as `Please check order T-1001. It arrived damaged.` | Agent calls pass through the gateway; its requests should appear in **Recent traces**. The simulator itself is a deterministic policy test and does not call an LLM. |
| **G1 · Admin UI** | Create and edit a team; change routing policy, RPM, token/budget limits, and blocked topics; create and deactivate a key. | Updated team and key tables. A new API key is shown once when created. |
| **G2 · Load test** | Run the Locust command under [Load-test procedure](#load-test-procedure). | Locust output and measured p95. Do not treat an unrun benchmark as a pass. |
| **G3 · Shadow traffic** | Create a `shadow` experiment with `{"candidate":"gemini","sample_rate":0.1}` and send ordinary tool-free requests. | Experiment report with candidate/baseline latency, cost, errors, request count, and answer similarity after the shadow worker processes events. |
| **Bonus · A/B and feedback** | Create an `ab` experiment using the UI's sample two-provider config. Send `auto` requests with the same **Sticky user key** to keep assignment stable; record a score against a request ID. | Variant report, feedback count/mean score, and feedback table. |
| **Bonus · MCP** | In **MCP client playground**, connect and list tools. Try `top_spending_team` with `{"day":"2026-12-26"}` (use a date with trace data), or leave arguments blank for yesterday. | Aggregate team spend, cache, or error metrics from the MCP server. The UI needs `MCP_URL` and `MCP_TOKEN`. |
| **Bonus · Hindi PII** | Use the Hindi-digit PII preset under **Gateway playground**. | Provider-facing text and persisted traces should use redacted placeholders. Detection is pattern-based and is not a guarantee of complete Hindi-language PII detection. |

### Notes for interpreting results

- A mock provider is useful for wiring checks, but it does not prove real-provider quality, quotas, or tool behavior.
- The cache test should preserve tenant isolation. A semantic match is best-effort and requires embeddings; requests with PII and tool calls intentionally bypass cache.
- The JSON-schema repair path can be provider-dependent because whether the initial answer is invalid is not deterministic.
- The human approval path is for eligible refunds **above ₹2,000**. A non-delivered order or a request outside the seven-day window is rejected by policy before human approval.
- The hosted reference agent has no dedicated web chat endpoint. Run the CLI agent locally as described below; the Admin UI simulator is not a substitute for that agent loop.
- The project does not publish a 50-stream benchmark result yet. Measure it on the target machine and include hardware and configuration with any result.

## Architecture at a glance

```text
Product teams / refund agent
          |
          v
 OpenAI-compatible Gateway -----> Groq / Gemini / mock
          |                         routing, retry, fallback
          |                         guardrails, cache, budgets
          +---- Redis Streams ----> trace and shadow workers
          |                              |
          +------------------------------v
                                  PostgreSQL + pgvector
                                         ^
             Streamlit Admin UI <---- Platform API
                     |
                     +---------------> MCP analytics server
```

See [ARCHITECTURE.md](ARCHITECTURE.md) for request flows, service boundaries, data handling, and operational limits.

## Local setup

### Requirements

- Python 3.11 or later
- Docker Desktop/Engine with Docker Compose
- Groq and Google AI Studio credentials for real provider calls (the mock provider is available for basic checks)

### Start the platform

1. Clone the repository and open its directory.
2. Create local configuration:

   ```bash
   cp .env.example .env
   ```

3. Set `ADMIN_TOKEN`, `MCP_TOKEN`, `GROQ_API_KEY`, and `GEMINI_API_KEY` in `.env`. Keep this file private.
4. Start the services:

   ```bash
   docker compose up --build
   ```

5. Open the local services:

   - Admin UI: <http://localhost:8501>
   - Gateway: <http://localhost:8000> and <http://localhost:8000/docs>
   - Platform API: <http://localhost:8001> and <http://localhost:8001/docs>
   - MCP health: <http://localhost:8002/health>; MCP endpoint: <http://localhost:8002/mcp>

6. In the UI, create a team and copy its API key. Keys are not shown again after creation.
7. Seed the mock order database:

   ```bash
   docker compose exec platform python -m agent.seed_orders
   ```

8. Run the reference agent through the gateway:

   ```bash
   docker compose exec -e AGENT_API_KEY=YOUR_TEAM_KEY platform python -m agent.refund_agent
   ```

   Example input: `Please check order T-1001. It arrived damaged.`

## API quick reference

### Chat completions

```bash
curl -X POST https://tomato-gateway.onrender.com/v1/chat/completions \
  -H 'Authorization: Bearer YOUR_TEAM_KEY' \
  -H 'Content-Type: application/json' \
  -d '{"model":"auto","messages":[{"role":"user","content":"Explain the refund policy briefly."}]}'
```

Streaming uses the same endpoint and body with `"stream":true`. Requests accept the OpenAI tools format. Use the per-team `auto` (or another unknown model name) to invoke the team's routing policy.

Chaos example:

```bash
curl -X POST https://tomato-gateway.onrender.com/v1/chat/completions \
  -H 'Authorization: Bearer YOUR_TEAM_KEY' \
  -H 'Content-Type: application/json' \
  -H 'X-Tomato-Chaos: fail-provider=groq' \
  -d '{"model":"auto","messages":[{"role":"user","content":"Hello Tomato"}]}'
```

Supported chaos provider names are `groq`, `gemini`, and `mock`.

### Admin API

Platform control endpoints require `Authorization: Bearer ADMIN_TOKEN`. Start with `/docs` for the deployed schema. The optional public evaluator hooks are only available when `ENABLE_EVAL_HOOKS=true`:

- `POST /api/eval/team` creates an evaluation team and returns an API key.
- `GET /api/eval/providers` lists accepted chaos-provider names.

The team-creation hook intentionally has no admin auth for evaluator compatibility. Keep it disabled outside the evaluation window.

## Deployment and wake-up behavior

The Render blueprint defines gateway, platform, and MCP services in Singapore. PostgreSQL and Redis URLs, provider credentials, and tokens are deployment secrets; see `render.yaml` and `.env.example` for variable names. The Admin UI is deployed separately on Streamlit Community Cloud and needs `PLATFORM_URL`, `ADMIN_TOKEN`, `GATEWAY_URL`, `MCP_URL`, and `MCP_TOKEN` configured as Streamlit secrets/environment variables.

Render Free services can sleep when idle. At the start of judging, open the health URLs above, wait a few minutes for sleeping services to start, and retry the UI operation if its first request fails. The trace/shadow workers run inline with the platform service in the current blueprint, so a cold or sleeping platform service also delays persisted traces and experiment reports.

## Load-test procedure

The Locust scenario uses concurrent SSE requests and reports a gateway-overhead estimate by subtracting provider duration from client-observed stream time. From a local environment with the services running and a test team key:

```bash
TEAM_API_KEY=YOUR_TEAM_KEY locust -f locustfile.py --headless -u 50 -r 10 -t 5m --host http://localhost:8000
```

Record machine CPU/RAM, provider, Redis/database placement, and the reported p95. The estimate still includes client/network overhead. **No measured benchmark result is claimed in this repository.**

## Run the automated tests

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pytest -q
```

Test files cover gateway contracts, guardrails, platform/gateway integration, refund approval, retry policy, routing/experiments, semantic scope/billing, MCP auth, and connectivity diagnostics. Running the suite is separate from the judge-facing UI checks above.

## Current limits

- Provider prices are illustrative INR estimates; update them against provider billing data before production use. Usage is reconciled from provider-reported tokens where available.
- Semantic caching depends on Gemini embeddings and pgvector. It fails open if embedding or vector lookup is unavailable.
- Topic and Hindi PII detection are heuristics. Do not treat them as complete compliance controls.
- The reference agent is a CLI example, not a production customer chat service. Approval waits are bounded by `REFUND_APPROVAL_WAIT_SECONDS` (default 600 seconds); a timed-out request remains pending for an admin decision.
- Free hosting has cold starts, quotas, and limited worker guarantees. This is a hackathon platform, not a production-certified service.
- The hosted Admin UI URL is intentionally not guessed; use the exact Streamlit Community Cloud link shared by the project owner.
