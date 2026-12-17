<p align="center">
  <img src="https://img.shields.io/badge/Python-3.12%2B-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python 3.12+" />
  <img src="https://img.shields.io/badge/FastAPI-async-009688?style=for-the-badge&logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/LangGraph-tenant%20graphs-1C3C3C?style=for-the-badge" alt="LangGraph" />
  <img src="https://img.shields.io/badge/MongoDB-source%20of%20truth-47A248?style=for-the-badge&logo=mongodb&logoColor=white" alt="MongoDB" />
  <img src="https://img.shields.io/badge/Docker-port%208000-2496ED?style=for-the-badge&logo=docker&logoColor=white" alt="Docker" />
</p>

<h1 align="center">Email Tagging</h1>

<p align="center">
  <strong>Open-source, self-hosted AI email tagging: turn noisy threads into clean, confidence-scored tags.</strong><br/>
  Gmail and Outlook auto-labeling · multi-tenant · config-driven · async everywhere
</p>

---

**Most AI email classifiers are one giant prompt and a pile of labels.** This open-source, self-hosted email tagging service treats tagging as infrastructure.

Each tenant defines its own buckets and tags in MongoDB. Every bucket becomes its own LangGraph node, all buckets tag the same email in parallel, and a validator reviews the candidates before the API answers. Add a tenant without touching code; edit its prompts without redeploying.

No Gmail or Outlook code lives here. A separate connector owns OAuth, fetching, normalization, and label application, then sends canonical email threads to `POST /v1/tag`. This service stays generic, testable, and provider-agnostic.

<p align="center">
  <a href="#why-this-exists">Why</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#in-gmail">In Gmail</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#your-first-tenant">First tenant</a> ·
  <a href="#tag-an-email">Tag an email</a><br/>
  <a href="#admin-api">Admin API</a> ·
  <a href="#tenant-config">Tenant config</a> ·
  <a href="#prompts-and-versions">Prompts</a> ·
  <a href="#project-map">Project map</a> ·
  <a href="#boundaries-and-design-notes">Design notes</a>
</p>

---

## Why this exists

- **Buckets beat mega-prompts.** A bucket is one small tag domain such as "order issues" with its own focused labels, so the model is never juggling forty unrelated labels at once.
- **Prompts are data.** Prompt templates live in MongoDB, keyed per tenant/type/node/provider and versioned. Edit and reload — no deploy.
- **Mongo is the source of truth.** Startup compiles one graph per tenant and caches it in memory. Requests never rebuild graphs.
- **Parallel, then validated.** Buckets run concurrently; a separate validator provider/model reviews the candidates, and code enforces the tenant's confidence threshold.
- **Failures are honest.** If a provider fails after retries, the whole request fails with a clear `502` and a stored failed run — no partial, half-guessed tag lists.

## How it works

```text
                     ┌──────────────────────────────────┐
   POST /v1/tag ───▶ │  cached tenant graph             │
                     │  (compiled once, reused forever) │
                     └─────────────────┬────────────────┘
                                       │ structured email thread
        ┌──────────────────────────────┼──────────────────────────────┐
        ▼                              ▼                              ▼
  ┌───────────────┐              ┌───────────────┐              ┌───────────────┐
  │ bucket A      │              │ bucket B      │              │ bucket C      │
  │ tags email    │              │ tags email    │              │ tags email    │
  └───────┬───────┘              └───────┬───────┘              └───────┬───────┘
          └──────────────────────────────┼──────────────────────────────┘
                                         ▼  candidate tags
                          ┌──────────────────────────────┐
                          │ validator                    │
                          │ review · re-score · drop     │
                          └─────────────┬────────────────┘
                                        ▼
                          [{ "tag": "...", "confidence": 0.97 }]
```

A request travels through four small steps:

1. **Find the graph.** FastAPI reads the tenant's compiled graph from the in-process cache by `namespace`.
2. **Fan out.** The email goes to every bucket node at once. Each bucket uses the tenant's tagging provider and prompt.
3. **Fan in and validate.** Candidates merge into the validator, which sees the email, candidates, and threshold. Tags below the tenant threshold are dropped in code.
4. **Store and answer.** The run is written to MongoDB, then the API returns `run_id` and a flat list of `{tag, confidence}`.

## In Gmail

The tagging service stays provider-agnostic. The [Email Connector](https://github.com/Jai-Keshav-Sharma/email-connector) applies the returned tags as Gmail labels, creating any missing labels. A thread can match tags from several buckets at once:

![Gmail thread with payment_issue, product_inquiry, product_issue, quality_issue, and services_inquiry labels](docs/screenshots/gmail-multi-tag.png)

A single-tag thread follows the same path:

![Gmail thread with a product_inquiry label](docs/screenshots/gmail-single-tag.png)

---

## Quick start

### Run it locally

You need Python 3.12+, [uv](https://docs.astral.sh/uv/), a MongoDB instance, and any provider API keys used by your tenants.

```bash
git clone https://github.com/Jai-Keshav-Sharma/email-tagging.git
cd email-tagging
uv sync
cp .env.example .env   # fill in the values
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Open [http://localhost:8000/docs](http://localhost:8000/docs). Click **Authorize** in Swagger and paste `API_KEY` for `/v1/*` or `ADMIN_API_KEY` for `/admin/*`.

On startup, the app connects to Mongo, ensures indexes, loads every stored tenant, and caches its compiled graph. If Mongo is unreachable, startup fails fast instead of serving a broken app.

`GET /health` returns `{"status": "ok"}` without a key, for container and orchestrator liveness probes. It does not touch Mongo or providers, so a slow dependency cannot mark a healthy process as dead.

### Or run it in a container

```bash
docker build -t email-tagging .
docker run --name email-tagging --env-file .env -p 8000:8000 email-tagging
```

The container exposes port `8000`, runs as a non-root user, and starts a single uvicorn worker (the graph cache is per process). `.env` is not baked into the image; `--env-file .env` supplies the configuration at runtime.

> [!NOTE]
> `MONGODB_URI` must be reachable from inside the container. For Docker Desktop on the host machine, that usually means using `host.docker.internal` in the URI; in a compose/Kubernetes setup, use the Mongo service name.

> [!IMPORTANT]
> Keep values in `.env` unquoted. Local dotenv parsing strips quotes, but `docker run --env-file` does not, so `MONGODB_URI="..."` reaches the container with literal quotes and fails URI parsing.

Run the seeder inside the container with:

```bash
docker exec email-tagging python scripts/seed_prompts.py --namespace acme-ecom
```

### Environment variables

| Variable | Required | Purpose |
|---|---|---|
| `MONGODB_URI` | Yes | MongoDB connection URI. |
| `API_KEY` | Yes | Key for `X-API-Key` on `/v1/*` routes. |
| `ADMIN_API_KEY` | Yes | Key for `X-API-Key` on `/admin/*` routes. |
| `MONGODB_DB` | No (`email_tagger`) | Mongo database name. |
| `OPENAI_API_KEY` | Provider-dependent | Required when a tenant uses `openai`. |
| `ANTHROPIC_API_KEY` | Provider-dependent | Required when a tenant uses `anthropic`. |
| `GEMINI_API_KEY` | Provider-dependent | Required when a tenant uses `gemini`. |
| `TYPESAFE_API_KEY` | Provider-dependent | Required when a tenant uses `jev`. |
| `LANGSMITH_TRACING` | No | Set `true` to enable LangSmith tracing. |
| `LANGSMITH_API_KEY` | Required when tracing | LangSmith API key. |
| `LANGSMITH_PROJECT` | No (`default`) | LangSmith project name. |
| `LANGSMITH_ENDPOINT` | No | Override the LangSmith endpoint (for example the EU region). |

Collection names are also configurable via `MONGODB_PROMPTS_COLLECTION`, `MONGODB_TENANTS_COLLECTION`, `MONGODB_GRAPHS_COLLECTION`, and `MONGODB_RUNS_COLLECTION` (defaults: `prompts`, `tenants`, `graphs`, `runs`).

### Tracing (optional)

Tracing is environment-only: LangChain/LangGraph attach the LangSmith tracer, so no code changes are needed. Add these to `.env`:

```bash
LANGSMITH_TRACING=true
LANGSMITH_API_KEY=lsv2_...
LANGSMITH_PROJECT=email-tagging
```

The app loads `.env` into the process environment at startup, so the normal run command picks them up; Docker gets the same variables through `--env-file .env`. Restart the server, and each `POST /v1/tag` appears as a trace containing the graph run, one span per bucket node, the provider calls with their prompts and structured output, and the validator.

> [!WARNING]
> Traces include full prompts, email bodies, and model outputs. Keep tracing off for real customer mail unless that data may leave your infrastructure; a self-hosted open-source tracer is the alternative.

---

## Your first tenant

Tenant setup is a short three-step handshake, because prompts are real data and never hidden defaults in code.

> [!TIP]
> The included [examples/acme-ecom.yaml](examples/acme-ecom.yaml) uses Gemini (`gemini-3.5-flash-lite`) for both tagging and validation. Set `GEMINI_API_KEY`, or edit the `tagging` and `validation` providers in the YAML to match the keys you have.

### 1. Create the tenant

```bash
curl -sS -X POST http://localhost:8000/admin/tenants \
  -H "X-API-Key: $ADMIN_API_KEY" \
  -H "Content-Type: application/yaml" \
  --data-binary @examples/acme-ecom.yaml
```

```json
{
  "namespace": "acme-ecom",
  "graph_version": 1,
  "status": "error",
  "error": "LookupError: No prompt for namespace='acme-ecom', type='tagging', node='customer inquiries', provider='llm'"
}
```

That `error` is expected on a brand-new tenant: the config is saved, but no prompts exist yet. Setup moves on.

### 2. Seed starter prompts

```bash
uv run python scripts/seed_prompts.py --namespace acme-ecom
```

```text
insert  tagging node='customer inquiries' provider='llm' version=1
insert  tagging node='order issues' provider='llm' version=1
insert  validation node='validator' provider='llm' version=1
Seeded namespace='acme-ecom': inserted=3 skipped=0. Reload the tenant to apply new prompts.
```

The seeder reads the tenant's stored config, creates only the prompt keys that are needed, validates every template, and inserts missing prompts at version `1`. Run it again anytime: existing prompts are skipped and never overwritten, so hand edits are safe. After seeding, MongoDB is the truth.

### 3. Reload the tenant

```bash
curl -sS -X POST http://localhost:8000/admin/tenant/reload \
  -H "X-API-Key: $ADMIN_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"namespace": "acme-ecom"}'
```

```json
{
  "namespace": "acme-ecom",
  "graph_version": 2,
  "status": "loaded",
  "error": null
}
```

The config and prompts are now compiled into a graph, swapped into the cache, and ready for traffic.

---

## Tag an email

```bash
curl -sS -X POST http://localhost:8000/v1/tag \
  -H "X-API-Key: $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "namespace": "acme-ecom",
    "source": "gmail",
    "mailbox": "support@acme.com",
    "message_id": "18f2c9b7d1a2",
    "thread_id": "18f2c9a1e4b0",
    "subject": "Re: order 1234",
    "messages": [
      {
        "message_id": "18f2c9b7d1a2",
        "internet_message_id": "<abc123@mail.example.com>",
        "from": { "name": "Jane Doe", "email": "customer@example.com" },
        "to": [ { "name": "Acme Support", "email": "support@acme.com" } ],
        "sent_at": "2026-12-14T10:00:00Z",
        "received_at": "2026-12-14T10:00:02Z",
        "body_text": "I was charged twice for order 1234. Please refund the extra charge."
      }
    ]
  }'
```

```json
{
  "run_id": "0b82f0447d6e43f5b604205f06ca832e",
  "tags": [
    { "tag": "payment_issue", "confidence": 0.97 }
  ]
}
```

A few things worth knowing:

- `run_id` is a UUID4 hex string. Every tagging attempt that reaches a tenant graph — success or failure — writes a document to `runs` containing the full thread, candidates, final tags, provider/model, timings, and any error, ready for a future dashboard.
- `tags` is flat and may be empty. The response returns only `tag` and `confidence`; optional reasons and tag descriptions stay internal in the stored run.
- `messages` is structured (addresses, timestamps, `body_text`, optional `body_html`) so the model can tell speakers and message order apart. Nothing is trimmed, cleaned, or guessed here; the connector sends canonical fields as-is.
- Allowed `source` values are `gmail`, `outlook`, and `other`. `message_id` at the top level and each message's `from` and `body_text` are required; `thread_id` and `subject` are optional.

---

## Admin API

All admin routes use `X-API-Key: <ADMIN_API_KEY>`. IDs stay in JSON bodies, never in URL paths.

| Route | Body | What it does |
|---|---|---|
| `POST /admin/tenants` | Tenant config as JSON or YAML | Creates or updates the tenant, increments `config_version`, attempts a new graph build, and hot-swaps it into the cache on success. A failed build still returns `200` with `status: "error"` and the error text, because the config was saved. Invalid JSON/YAML or invalid config returns `400 invalid_tenant_config`. |
| `POST /admin/tenant/reload` | `{"namespace": "..."}` | Rebuilds that tenant from its stored config and current highest prompt versions. Missing tenant returns `404 tenant_not_found`. |
| `POST /admin/reload` | none | Rebuilds all tenants and prunes cached graphs whose tenant docs no longer exist. Returns an array of build results. |
| `POST /admin/tenant/delete` | `{"namespace": "..."}` | Deletes the tenant document and unloads its cached graph. Prompt, graph, and run history stay in Mongo. Returns `{"namespace": "...", "deleted": true}`; `404` if it did not exist. |
| `GET /admin/tenants` | none | Lists tenant documents sorted by namespace, each with `status` and `active_graph_version` from the in-memory cache (`null` when nothing is loaded). |

Build results (from create, update, and reload) have the shape `{"namespace", "graph_version", "status", "error"}`.

A failed rebuild keeps the last-known-good graph active: the new build attempt is recorded as an error graph version and the tenant document is marked `error`, but existing traffic keeps using the previously cached graph until a later build succeeds.

## Error envelope

Every error — auth, validation, not found, and tagging failures — uses one envelope:

```json
{
  "error": {
    "code": "tagging_failed",
    "message": "Tagging failed",
    "run_id": "0b82f0447d6e43f5b604205f06ca832e"
  }
}
```

| Status | Code | When |
|---|---|---|
| `400` | `invalid_tenant_config` / `bad_request` | Admin config body is bad JSON/YAML or fails tenant schema validation. |
| `401` | `unauthorized` | Missing or wrong `X-API-Key` (also sends `WWW-Authenticate: APIKey`). Missing and wrong keys get the same generic message. |
| `404` | `tenant_not_found` / `not_found` | Tenant is not loaded for `/v1/tag`, does not exist for admin reload/delete, or the route is unknown. |
| `405` | `method_not_allowed` | Wrong HTTP method. |
| `422` | `validation_error` | Request model validation failed; message lists `field.path: reason` entries. |
| `502` | `tagging_failed` | A graph/provider call failed after retries. A failed run is stored with the same `run_id`, empty candidates/tags, and the error detail; provider error text is kept in the run and server logs, not returned to the caller. |

`run_id` is `null` except on `502 tagging_failed`.

---

## Tenant config

A tenant is a YAML or JSON document keyed by `namespace`:

```yaml
namespace: acme-ecom

tagging:
  provider: gemini         # jev | openai | anthropic | gemini
  model: gemini-3.5-flash-lite

validation:
  provider: gemini         # openai | anthropic | gemini (Jev is tagging-only)
  model: gemini-3.5-flash-lite

threshold: 0.3             # final tags below this are dropped

buckets:
  - name: order issues
    description: "Customer has a problem with an existing order or service."
    instructions: "Only tag problems with orders that already exist."
    examples:
      - "I was charged twice for order 1234."
    tags:
      - name: payment_issue
        description: "Charged wrong, payment failed, refund missing."
      - name: product_issue
        description: "Product arrived broken, wrong, or not as described."
```

The full two-bucket e-commerce example is in [examples/acme-ecom.yaml](examples/acme-ecom.yaml).

- `threshold` defaults to `0.3` and must be between `0` and `1`.
- Bucket names must be unique within a namespace; `validator` is reserved.
- Tag names must be unique within a bucket. They are not required to be globally unique in v1.
- Bucket and tag descriptions are required. `instructions` and `examples` are optional; each example is a free-form string.
- `validation.provider` cannot be `jev`.
- Upload the same body as `application/json` or `application/yaml`; both carry the same schema.

## Providers

| Provider | Tagging | Validation | Environment key |
|---|---|---|---|
| `jev` | Yes | No | `TYPESAFE_API_KEY` |
| `openai` | Yes | Yes | `OPENAI_API_KEY` |
| `anthropic` | Yes | Yes | `ANTHROPIC_API_KEY` |
| `gemini` | Yes | Yes | `GEMINI_API_KEY` |

A tenant picks one tagging provider/model for all its buckets and an independent validation provider/model. Generative providers use structured output and may return an optional per-tag `reason`. Jev uses TypeSafe's `Noul` yes/no classifier, one calibrated question per tag, and returns no `reason` (`null` internally). Model strings are passed through to the provider integration.

## Prompts and versions

Prompt templates live in the `prompts` collection. There is no fallback prompt in code: a missing prompt fails the tenant build with a clear error.

Each document has the shape:

```json
{
  "namespace": "acme-ecom",
  "type": "tagging",
  "node": "order issues",
  "provider": "llm",
  "version": 1,
  "template": "...",
  "updated_at": "2026-12-14T10:00:00Z"
}
```

- `type` is `tagging` or `validation`; `node` is a bucket name or `validator`; `provider` is `llm` or `jev`.
- The highest `version` for a `(namespace, type, node, provider)` key is used on the next build.
- To change a prompt, edit the document or add a new version with a higher `version`, then call `POST /admin/tenant/reload` (or restart the server). Edits take effect on the next build, never mid-request.
- The seeder inserts missing prompts at version `1` and skips any key that already has a prompt — at any version. It never overwrites or bumps your edits.

Templates use simple named placeholders:

`{node_name}` · `{node_description}` · `{node_instructions}` · `{node_examples}` · `{tags}` · `{candidates}` · `{threshold}` · `{tag_name}` · `{tag_description}` · `{mailbox}` · `{email}`

Required placeholders depend on prompt type/provider; unknown placeholders, missing required placeholders, and empty templates fail validation at build/seed time.

---

## Project map

| Area | Files | What lives there |
|---|---|---|
| API | `app/main.py`, `app/routes.py`, `app/auth.py`, `app/errors.py` | FastAPI lifespan, routers, health probe, API-key guards, standard error envelope. |
| Config & data | `app/settings.py`, `app/schemas.py`, `app/tenant_config.py`, `app/db.py` | Env settings, canonical email/tag request models, tenant YAML/JSON validation, async Mongo client and indexes. |
| Tagging core | `app/nodes.py`, `app/graph.py`, `app/graph_registry.py` | Bucket and validator node factories, per-tenant graph build and retry policy, in-memory cache with versioned builds and admin reload logic. |
| Prompts & providers | `app/prompts.py`, `app/providers/base.py`, `app/providers/llm.py`, `app/providers/jev.py` | Versioned prompt loading/rendering, provider interface, generative structured-output adapter, Jev classifier adapter. |
| Setup & ops | `scripts/seed_prompts.py`, `examples/acme-ecom.yaml`, `Dockerfile`, `.dockerignore` | Idempotent starter prompt seeding, example tenant, production-focused container image. |
| Design | `DESIGN.md` | The full design record: flows, schemas, decisions, rejected alternatives, and boundaries. |

## Boundaries and design notes

- **One worker per process/container.** Compiled graphs are cached in process memory, so run one uvicorn worker and scale by running more containers. In a multi-container deployment, call `POST /admin/tenant/reload` on the container that needs the update (or restart it).
- **Tagging only in v1.** Runs already store the full thread, candidates, final tags, provider/model, and timings for a future dashboard and auto-reply features; those endpoints are not built yet.
- **No partial tags.** If any bucket call fails after retries, the request fails with `502`, and the failed run is recorded with `error`. The whole graph either succeeds or fails together.
- **Last-known-good stays live.** A failed reload marks the tenant `status: "error"` and records a new error graph version, but the previous cached graph keeps serving until a successful build replaces it.
- **Connector boundary is deliberate.** Gmail/Outlook OAuth, fetching, normalization, webhook/polling, and label application belong to a separate connector service. This service only knows canonical request fields and never calls Gmail or Microsoft Graph.

---

<p align="center">
  <sub>FastAPI · LangGraph · MongoDB · uv · Docker</sub><br/>
  <sub>Curious why something is built this way? <a href="DESIGN.md">DESIGN.md</a> has the decisions, trade-offs, and alternatives that were left on the table.</sub>
</p>
