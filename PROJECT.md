# Tomato AI Platform — Project Context

Last updated: 2026-12-27

This file is the implementation handoff and status summary. It describes the repository and the evidence available from code inspection. A feature being present in code does not by itself prove that the deployed service works against live providers or production infrastructure.

## Project goal

Tomato gives internal product teams a common OpenAI-compatible LLM gateway instead of separate direct integrations. The platform centralizes provider selection, resilience, team limits, privacy guardrails, prompt versions, evaluation, traces, and a refund-resolution agent.

## Services and entry points

| Service | Code | Local address | Production hostname from deployment configuration |
| --- | --- | --- | --- |
| Gateway/data plane | `gateway/main.py` | `localhost:8000` | `tomato-gateway.onrender.com` |
| Platform/control plane | `platform_service/main.py` | `localhost:8001` | `tomato-platform.onrender.com` |
| Admin UI | `ui/admin.py` | `localhost:8501` | Streamlit Community Cloud URL is managed outside this repository |
| MCP analytics | `mcp_server/server.py` | `localhost:8002/mcp` | `tomato-mcp.onrender.com/mcp` |
| Trace worker | `workers/trace_worker.py` | Compose service | Runs inline in the Render platform process when enabled |
| Shadow worker | `workers/shadow_worker.py` | Compose service | Runs inline in the Render platform process when enabled |
| Eval runner | `workers/eval_runner.py` | Triggered by CLI or authenticated platform endpoint | Uses a supplied team key to call the gateway |

Production hosts are the expected Render names; confirm their live health before a demo. Streamlit's public URL cannot be inferred from this repo. Never store production secrets in this document.

## Implementation map

- `gateway/`: OpenAI-compatible request handling, provider adapters, routing, retries, breaker, billing, exact/semantic cache, experiments, and latency.
- `platform_service/`: admin-authenticated team/key/policy APIs, dashboard, prompts, evaluations, experiments, refund approvals, and connectivity diagnostics.
- `shared/`: settings, SQLAlchemy models, database setup, Redis client, API-key hashing, and PII/topic guardrails.
- `workers/`: async trace persistence, shadow comparisons, and prompt/model evaluation runs.
- `ui/admin.py`: Streamlit UI for operations and checkpoint walkthroughs. Gateway Playground sends direct team-key requests to the configured gateway.
- `agent/`: reference refund agent and deterministic order/refund tools. Model calls use the gateway.
- `mcp_server/`: bearer-authenticated, read-only trace analytics tools.
- `tests/`: focused pytest coverage for contracts, guardrails, retry/routing, refund approval, integration, cache/billing, MCP auth, and diagnostics.
- `locustfile.py`: concurrent streaming load scenario.

## Checkpoint status by implementation evidence

Status words here mean **implemented** (code path exists), **partial** (some criteria or environments remain unverified), and **pending evidence** (must be exercised in the target deployment). These are not claims of completed judging acceptance.

| Checkpoint | Current implementation | Remaining evidence / caveat |
| --- | --- | --- |
| M1 Gateway | OpenAI-style chat completions, SSE, tools format, team API keys, Groq/Gemini/mock adapters. | Validate live Groq and Gemini streaming/tool calls in the hosted gateway. The Admin Gateway playground supports request checks. |
| M2 Resilience | Policy routing, retry/backoff, provider fallback, circuit breaker, request-scoped chaos header. | Exercise real outage/429/5xx/timeout cases and verify fallback traces against the deployed providers. |
| M3 Limits | Team RPM and INR/token budget controls with reservation/reconciliation. | Verify provider usage reconciliation and `429` paths with deployed Redis/providers. |
| M4 Cache | Redis exact cache and optional team-scoped pgvector semantic cache; threshold/TTL settings and hit metric. | Confirm Gemini embedding access, pgvector extension, tenant isolation, and similarity behavior with representative cases. |
| M5 Guardrails | Phone/email/Aadhaar/PAN redaction, Devanagari digit normalization, blocked topics, JSON schema validation with one repair attempt. | Heuristic detection is not a complete compliance guarantee. Exercise logs and provider-bound request path in deployment. |
| M6 Prompts/evals | Immutable prompt versions, promotion, built-in four-way evaluation runner, persisted run/case metrics, evaluation UI trigger. | Run the 80-call UI evaluation with live provider credentials and a funded test team; inspect complete run results. |
| M7 Observability | Async Redis Stream trace path, dashboard, request traces with route/provider/tokens/cost/latency/cache/fallback/error. | Confirm inline worker readiness and eventual trace persistence on the hosted service. |
| M8 Refund agent | CLI agent with gateway calls, mock order database, deterministic refund tools, pending human approval for eligible amounts above ₹2,000. | Execute the agent loop end-to-end. Admin simulator tests refund policy but is not the LLM agent. |
| G1 Admin UI | Team/key/budget/policy controls, blocked topics, refund workflow, prompt registry, experiments, gateway/MCP playgrounds. | Hosted UI URL and secret configuration are outside this repository; smoke test after cold start. |
| G2 Load test | Locust scenario for concurrent SSE traffic. | No measured 50-stream/p95 result is recorded. Run and report machine/configuration and actual result. |
| G3 Shadow | Sampled tool-free candidate requests and comparison report. | Run against live providers and confirm worker/report data. |
| Bonus MCP/A-B/Hindi PII | Read-only MCP analytics; weighted sticky A/B with feedback; Devanagari digit normalization in PII regex processing. | Verify MCP credentials/host allowlist, A/B sample sizes, and the limits of heuristic Hindi PII coverage. |

## Important runtime behavior

- Set `ENABLE_EVAL_HOOKS=true` only when public evaluator hooks are required. `/api/eval/team` is intentionally unauthenticated for evaluator compatibility and creates an API key; disable the hooks outside that window.
- The Admin UI evaluation endpoint is separate from those hooks. It requires the admin token and a team API key, and launches four prompt/model runs (20 cases each). It consumes provider quota and team budget.
- Refunds above ₹2,000 require an admin approval only after the order passes the delivery and seven-day policy checks. Missing/non-delivered orders are rejected by policy.
- Trace persistence is asynchronous. A request can complete before its trace is visible in the dashboard.
- Render Free services can sleep. Allow several minutes for startup and retry a request after waiting.
- The benchmark target and live deployment behavior must be supported by measured evidence, not implementation descriptions.

## Local development

Use `.env.example` as the configuration template and `docker-compose.yml` for local PostgreSQL/pgvector, Redis, gateway, platform, workers, MCP, and UI. Keep `.env` out of version control. Commands and judge walkthroughs are in `README.md`; component boundaries and request flows are in `ARCHITECTURE.md`.

## Validation record

The documentation update was checked for Markdown/code formatting and consistency with the source/configuration. No runtime tests, live provider acceptance test, load test, deployment, or benchmark was run as part of the documentation update.
