# Email Tagging Service — Design Notes

Status: **design agreed, implementation in progress.**
Last updated: 2026-12-15
Purpose: capture every agreed decision so nothing is lost between sessions.

---

## 1. Goal

Multi-tenant, config-driven email tagging service, intended to be open-sourced.

- Framework: **LangGraph**, **FastAPI**, **Python** (async everywhere).
- v1 scope: **tagging only**. Auto-reply comes later.
- Tags are returned as a flat list, ready for a future Gmail/Outlook inbox integration.
- Balance speed vs quality; Jev is a first-class provider because it fits that goal.

---

## 2. Flow

Per email (`subject` + `thread`):

```
START
  ├─ tagging node: bucket_1  ─┐
  ├─ tagging node: bucket_2  ─┤  all buckets run in parallel,
  ├─ ...                     ─┤  each gets the same input
  └─ tagging node: bucket_N  ─┘
            │  (fan-in: candidate tags with confidence)
            ▼
     validator node  (own provider/model, may differ from tagging)
            │  removes invalid / low-confidence tags, adjusts confidence
            ▼
           END  →  [{tag, confidence}, ...]
```

- One node per bucket. Buckets are kept separate on purpose: a bucket is one
  tag "domain", so the LLM is never confused by unrelated tags, which improves
  reliability.
- A bucket can emit **zero or more** tags. Zero is not treated specially; tags
  simply fall below the threshold / fail validation.
- The validator only **removes / re-scores**. It never adds tags.
- Final output is flat: **`[{"tag": str, "confidence": float}]`** — no bucket
  names in the response.

---

## 3. Tenant configuration

Any number of buckets; any number of tags per bucket. A tenant is identified by
its `namespace`. Example (e-commerce tenant):

```yaml
namespace: acme-ecom

tagging:
  provider: gemini         # jev | openai | anthropic | gemini
  model: gemini-3.5-flash-lite

validation:
  provider: gemini         # may differ from tagging
  model: gemini-3.5-flash-lite

threshold: 0.3             # validator drops final tags below this

buckets:
  - name: customer inquiries
    description: "Customer is asking about something before buying."
    instructions: "..."    # optional, extra guidance for this bucket
    examples: []           # optional few-shot examples
    tags:
      - name: product_inquiry
        description: "Asks about product specs, availability, pricing."
      - name: services_inquiry
        description: "Asks about services offered."
      - name: staff_inquiry
        description: "Asks about a specific employee or department."

  - name: order issues
    description: "Customer has a problem with an existing order or service."
    tags:
      - name: product_issue
        description: "Product arrived broken, wrong, or not as described."
      - name: service_issue
        description: "Problem with a service that was delivered."
      - name: quality_issue
        description: "Quality of product/service is below expectation."
      - name: payment_issue
        description: "Charged wrong, payment failed, refund missing."
```

Rules:

- `namespace` is the tenant identifier used everywhere (API bodies, Mongo, logs).
- Each bucket's `name` is that tagging node's name. It is human-readable (e.g.
  `delivery issues`), must be unique within the namespace, and is the key used
  to find that node's prompt. `validator` is reserved and cannot be a bucket name.
- `tagging.provider/model` applies to **all** tagging nodes (one type of LLM
  per node type). `validation.provider/model` is configured independently.
- Tag names are **not** required to be globally unique in v1 (no enforcement).
- `threshold` defaults to `0.3` when omitted, per-tenant override allowed.
- No thread trimming / body cleaning config — the thread is sent as provided.
- YAML and JSON are both accepted at import time.

---

## 4. Provider abstraction

Single interface, e.g. `tag(bucket, email) -> list[{tag, confidence}]`, with two
adapter types:

1. **Generative** (OpenAI / Anthropic / Gemini)
   - One call per bucket, structured JSON output.
   - Output restricted to that bucket's tag enum.
   - Confidence is self-reported by the LLM.

2. **Jev** (TypeSafe AI, `langchain-typesafe` / `TypeSafeClassifier`)
   - Decision model, returns typed answers + calibrated probabilities; no
     generated text.
   - One call per **bucket**, containing N questions (one per tag in the bucket),
     e.g. `Noul` "does this email fall under `payment_issue`?".
   - Answers all N questions in one pass → N calibrated confidences.
   - 70–500 ms per call, no output token cost.
   - Model ids e.g. `jev-1.13`, alias `jev-latest`.

Per email: **B parallel tagging calls** (B = number of buckets) + **1 validator
call**. B parallel calls are cheap and keep concerns separated — this is not a
drawback.

Confidence caveat: Jev probabilities are calibrated; generative models only
self-report confidence. Thresholds are per-tenant, so this can be tuned.

API keys from env:

```
OPENAI_API_KEY
ANTHROPIC_API_KEY
GEMINI_API_KEY
TYPESAFE_API_KEY
```

---

## 5. Graph build & caching

- **MongoDB is the source of truth.** Tenant configs are read from Mongo.
- On **server startup**: read every tenant's stored config and the highest-version
  prompt templates, compile one LangGraph per tenant, cache it in memory.
- LangGraph objects are **not serialized** into Mongo. What is stored is the
  **build spec** (buckets, node ids, prompt versions, provider/model, threshold).
  The spec is derived from the tenant config + prompts used for that build and
  recompiled deterministically on every start/reload — functionally equivalent
  to "the graph lives in the DB".
- Cached graphs are **never rebuilt per request**.
- **One invalid tenant must not stop the others**: log it, mark its status,
  skip it, keep starting the rest.
- Graphs and prompts are **versioned**. Every build attempt (startup, reload,
  tenant upsert) creates a new version in `graphs`; version = highest existing
  version for the namespace + 1. A failed build records `status: "error"`,
  `error: "..."`, `spec: null`.
- **Failed rebuilds keep the last-known-good graph active.** The new graph is
  built first; only on success is the cache entry swapped. If an earlier graph
  was active, it stays in cache and keeps serving until a later build succeeds.
  The tenant doc is marked `status: "error"` with the error text meanwhile.
- Cache reads are lock-free lookups of a frozen snapshot; mutations are
  serialized with one `asyncio.Lock` in the single worker process. Delete
  removes the tenant doc and unloads the cached graph but keeps graph/prompt
  history. Reload-all prunes cache entries for tenant docs that no longer exist.
- Cache invalidation only via:
  - `POST /admin/tenant/reload` (body `{namespace}`) → rebuild + atomic swap
  - `POST /admin/reload` → rebuild all tenants
  - server restart
- Admin routes are guarded by the `X-API-Key` header checked against
  `ADMIN_API_KEY`.

### Prompts (Mongo-managed)

- Prompt **text** lives in the `prompts` collection — not generated in code, not
  embedded in the graph spec, not kept as prompt files in the repo.
- Each doc: `{ namespace, type, node, provider, version, template, updated_at }`.
  `type` is `tagging` or `validation` (easy to filter in Compass). `node` is the
  tagging node's name (the bucket `name`, e.g. `delivery issues`) or
  `"validator"` for the validation node. `provider` is `llm` or `jev`.
- Every tenant and every node has its own prompt. At startup and on every
  rebuild, the build loads the **highest `version`** for each
  `(namespace, node, provider)` and compiles it into that node.
- A missing prompt fails that tenant's build with a clear error (no fallback).
- Templates use named placeholders: `{node_name}`, `{node_description}`,
  `{node_instructions}`, `{node_examples}`, `{tags}`, `{candidates}`,
  `{threshold}`, `{tag_name}`, `{tag_description}`, `{mailbox}`, `{email}`.
  Required placeholders are checked at build time.
- Editing a prompt in Compass (or inserting a new version) takes effect on the
  **next restart or reload**. No watcher, no auto-reload.
- `scripts/seed_prompts.py --namespace <namespace>` reads the tenant config and
  inserts a starter prompt for each node that does not have one yet. It never
  overwrites existing prompts, so re-running it is safe after hand edits. The
  starter text lives in that script; after seeding, Mongo is the truth.
- The graph spec records which prompt versions it used
  (`spec.prompt_versions: { "<node>": <version> }`); prompt text is not
  duplicated into `graphs`.

---

## 6. API (v1)

### Tag an email

`POST /v1/tag`

```json
{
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
      "cc": [],
      "bcc": [],
      "reply_to": [],
      "sent_at": "2026-12-01T10:00:00Z",
      "received_at": "2026-12-01T10:00:02Z",
      "body_text": "I was charged twice for order 1234. Please refund.",
      "body_html": "<p>I was charged twice for order 1234. Please refund.</p>"
    }
  ]
}
```

`source` is `gmail`, `outlook`, or `other`. `message_id` is the provider's
immutable message id (Outlook callers must use `Prefer: IdType="ImmutableId"`).
`thread_id` maps to Gmail `threadId` / Graph `conversationId`. `from` and
`sender` are separate because shared/delegated mailboxes can differ. Times are
explicit: Gmail `internalDate` / `Date` header, Graph `receivedDateTime` /
`sentDateTime`. Bodies carry plain text for tagging and the original HTML
unchanged.

A connector outside this service is responsible for Gmail/Outlook OAuth,
webhooks or polling, fetching the message, normalizing it into this body, and
applying the returned tags as labels/categories. This service holds no mailbox
credentials and never calls Gmail or Microsoft Graph.

Response:

```json
{
  "run_id": "6f1c9a2b8d3e4f5a9b7c0d1e2f3a4b5c",
  "tags": [ { "tag": "payment_issue", "confidence": 0.91 } ]
}
```

`run_id` is a UUID4 hex string (`uuid.uuid4().hex`).

Thread is passed as a structured message list (not one dumped string) so the
model can tell speakers and order apart.

### Errors

All errors use one envelope:

```json
{ "error": { "code": "...", "message": "...", "run_id": null } }
```

- `400` — `invalid_tenant_config` (bad YAML/JSON or invalid tenant config) or
  `bad_request`
- `401` — `unauthorized` (missing or wrong `X-API-Key`; also sends
  `WWW-Authenticate: APIKey`)
- `404` — `tenant_not_found` / `not_found`
- `405` — `method_not_allowed`
- `422` — `validation_error` (request model validation; message joins
  `location: reason` entries)
- `502` — `tagging_failed` (a graph call failed after retries; the failed run
  is stored with `error`, and the envelope's `run_id` matches it)

`run_id` is `null` except on `502 tagging_failed`. Provider errors are stored on
the run (and in server logs), not returned in the response body.

### Admin

- `POST /admin/tenants` — create/update the tenant whose config is in the body
  (YAML or JSON, same schema as §3, keyed by `namespace`). Creates a new graph
  version, compiles it and hot-swaps it into the cache (no restart). Returns
  `{ "namespace", "graph_version", "status", "error" }` with status 200; a build
  failure still returns 200 with `status: "error"` and the error text because the
  config was stored. Invalid YAML/JSON or invalid tenant config returns 400
  `invalid_tenant_config`. The body schema is documented in OpenAPI for both
  `application/json` and `application/yaml`.
- `POST /admin/tenant/delete` — body `{ "namespace": "..." }`. Removes the tenant
  from `tenants` and unloads its cached graph. Returns
  `{ "namespace", "deleted": true }`; 404 `tenant_not_found` if no tenant doc or
  cached graph existed.
- `POST /admin/tenant/reload` — body `{ "namespace": "..." }`. Rebuilds that
  tenant from its stored config and returns the same result object as tenant
  create/update. Missing tenant returns 404 `tenant_not_found`.
- `POST /admin/reload` — rebuilds all tenants (and prunes cached tenants whose
  docs no longer exist). Returns a JSON array of the result objects above.
- `GET /admin/tenants` — returns a JSON array of tenant docs sorted by namespace,
  including their status and `active_graph_version` from the in-memory cache
  (`null` if none is loaded).

**No IDs in URL paths.** IDs always travel in request/response bodies.

### Auth

Every `/v1/*` and `/admin/*` route uses an `X-API-Key` header:

- `API_KEY` env var protects `/v1/*`.
- `ADMIN_API_KEY` env var protects `/admin/*`.

In FastAPI this is `APIKeyHeader(name="X-API-Key")` plus `Security(...)`, so the
Swagger UI shows an **Authorize** button — paste the key once and every "Try it
out" request sends it. Missing or wrong key returns 401.

### Health

`GET /health` (no auth) returns `{"status": "ok"}`. It is a liveness probe only:
it does not ping Mongo or providers, so it cannot flap because a dependency is
slow. Mongo being unreachable at startup already fails the process (fail fast),
and provider failures surface as `502` on the affected request.

---

## 7. MongoDB layout

DB name configurable (`MONGODB_DB`, default e.g. `email_tagger`). Driver:
**async PyMongo** (`AsyncMongoClient`; Motor is deprecated/EOL, so we use
PyMongo's native async API). Atlas free tier (M0) is sufficient.

Collection names are env-configurable (`MONGODB_PROMPTS_COLLECTION`,
`MONGODB_TENANTS_COLLECTION`, `MONGODB_GRAPHS_COLLECTION`,
`MONGODB_RUNS_COLLECTION`; defaults `prompts`, `tenants`, `graphs`, `runs`) so
they can be renamed later without code changes.

### `prompts` (versioned templates — source of truth for prompt text)
```json
{
  "namespace": "acme-ecom",
  "type": "tagging",
  "node": "order issues",
  "provider": "llm",
  "version": 1,
  "template": "... named placeholders ...",
  "updated_at": "..."
}
```

`type` is `tagging` or `validation`, so prompts can be filtered by kind in
Compass. `node` is a bucket name, or `"validator"` for the validation node. The
highest `version` per `(namespace, type, node, provider)` is used. Hand-editing
the latest doc in Compass works — a restart or reload picks it up. Inserting a
doc with a higher `version` also works.

### `tenants`
```json
{
  "namespace": "acme-ecom",
  "config": { ...raw config... },
  "config_version": 1,
  "status": "loaded",
  "error": null,
  "updated_at": "..."
}
```

### `graphs` (versioned build specs)
```json
{
  "namespace": "acme-ecom",
  "version": 1,
  "spec": {
    "nodes": [ ... ],
    "prompt_versions": { "customer inquiries": 1, "order issues": 1, "validator": 1 },
    "tagging": { "provider": "gemini", "model": "gemini-3.5-flash-lite" },
    "validation": { "provider": "gemini", "model": "gemini-3.5-flash-lite" },
    "threshold": 0.3
  },
  "status": "loaded",
  "error": null,
  "created_at": "..."
}
```

Old versions are kept. New versions are allocated as the **highest existing
`version`** for that namespace + 1. Startup/reload rebuilds from the current
tenant config + highest prompts (not from an old spec); a failed attempt stores
`status: "error"`, the error text, and `spec: null`.

### `runs` (one doc per tagged email — dashboard source)
```json
{
  "run_id": "6f1c9a2b8d3e4f5a9b7c0d1e2f3a4b5c",
  "namespace": "acme-ecom",
  "graph_version": 1,
  "source": "gmail",
  "mailbox": "support@acme.com",
  "message_id": "...",
  "thread_id": "...",
  "subject": "...",
  "messages": [ ...full thread as received... ],
  "candidates": [ { "node": "order issues", "tag": "payment_issue", "confidence": 0.84, "reason": null, "description": "Charged wrong, payment failed, refund missing." } ],
  "final_tags": [ { "tag": "payment_issue", "confidence": 0.91, "reason": null } ],
  "tagging": { "provider": "gemini", "model": "gemini-3.5-flash-lite" },
  "validation": { "provider": "gemini", "model": "gemini-3.5-flash-lite" },
  "timings_ms": { "tagging": 120, "validation": 900, "total": 1020 },
  "error": null,
  "created_at": "..."
}
```

Stores the **actual email + thread + tags**, so the dashboard can show raw
emails, per-tag counts, most/least used tags, etc. No dashboard endpoints in v1 —
only the data written to support it.

On success, `timings_ms` is the graph's `tagging`/`validation` timings plus the
API's wall-clock `total`. On a failed tagging request (502), a run doc is still
stored with the same `run_id`, empty `candidates`/`final_tags`, `timings_ms`
containing only `total`, and `error` set to `<ExceptionType>: <message>`.

Candidates and final tags may each carry an optional `reason` string. Generative
providers can supply one; Jev never emits one, so it is optional and always
stored as `null` for Jev runs. Candidates also carry the tag's configured
`description` so the validator prompt can show what each tag means. Reasons and
descriptions are internal (not returned by the tagging API) and exist for
debugging, validation quality, and the dashboard.

Indexes: `prompts(namespace, type, node, provider, version)` unique,
`graphs(namespace, version)` unique, `runs(run_id)` unique,
`runs(namespace, created_at)`, `runs(namespace, message_id)`,
`tenants(namespace)` unique.

---

## 8. Startup sequence

`uvicorn app.main:app` runs one FastAPI lifespan per process. On startup:

1. Create the graph registry on `app.state` and ensure Mongo indexes (this also
   connects to Mongo; fail fast if unreachable — Mongo is the source of truth).
2. Load all tenants (their stored configs are the source of truth).
3. For each tenant, load the highest prompt version per node/provider and compile
   from stored config + prompts using the same build path as reload → cache,
   recording a new graph version.
4. On failure, record an error graph version + tenant status `error` and continue
   with the other tenants.
5. Log the prompt and graph versions used per namespace.

On shutdown, the lifespan closes the Mongo client after in-flight requests finish.
The same close runs if startup fails partway. An exception before startup finishes
propagates, so uvicorn exits instead of serving with a broken app.

### Tracing (optional)

LangSmith tracing is enabled by environment alone (`LANGSMITH_TRACING`,
`LANGSMITH_API_KEY`, `LANGSMITH_PROJECT`); LangChain/LangGraph attach the tracer,
so no graph or provider code changes. `.env` is loaded into the process
environment at startup, so the normal run command works. Traces contain full
prompts and email bodies; keep tracing off for sensitive mail or use a
self-hosted tracer.

---

## 9. Concurrency

- Fully async: async PyMongo, async provider clients, async FastAPI routes.
- Buckets within one email run via `asyncio.gather`.
- Many emails are processed concurrently; no blocking between requests.
- Cache writes use atomic swap (build new graph, then replace reference).

---

## 10. Explicit non-goals for v1

- Auto-reply / drafting.
- Dashboard UI or dashboard endpoints (data capture only).
- Thread trimming, body cleaning, token budgeting.
- Global tag-name uniqueness validation.
- Validator adding tags.
- Per-tenant API keys (one global `API_KEY` in v1).
- Live prompt reloading (edits apply on restart or admin reload).

---

## 11. Remaining questions

None. The design is locked as of 2026-12-08.

## 12. Resolved decisions

- Tenant setup happens through `POST /admin/tenants` (seeding + the future setup
  UI). Mongo is the source of truth.
- Request schema: top-level `namespace`, `source`, `mailbox`, required
  `message_id`, optional `thread_id`, `subject`, and `messages` with structured
  `from`/`sender`/`to`/`cc`/`bcc`/`reply_to`, explicit `sent_at`/`received_at`,
  and `body_text`/`body_html`. The external connector owns Gmail/Outlook OAuth,
  fetching, normalization, and label application.
- Validator with Jev: final confidence = Jev's probability, no blending with the
  tagger's score.
- Optional per-tag `reason` stored when the provider supports it; Jev never does.
- Collection names env-configurable for later renaming.
- Tag-name uniqueness is not enforced in v1.
- Bucket failure policy: if any bucket call fails after retries, the whole request
  fails (502). No partial tags. The run is recorded with `error`.
- Every run gets an internal unique `run_id`. It is returned in the tagging
  response alongside `tags`.
- No model allowlist. Whatever `model` string the user puts in config is passed
  through to the provider.
- IDs are never in URL paths; the tenant identifier is `namespace`, carried in
  request/response bodies.
- Auth via `X-API-Key`: `API_KEY` for `/v1/*`, `ADMIN_API_KEY` for `/admin/*`.
  Works with FastAPI's Swagger "Authorize" button.
- Graphs are versioned in `graphs`; the highest `version` per namespace is used
  at startup and on rebuild.
- `run_id` is stored on every `runs` doc and returned in the tagging response.
- Prompt text lives in Mongo (`prompts` collection), not in code or the graph
  spec. One prompt per `(namespace, node, provider)`, highest version used.
- Editing a prompt by hand in Compass applies on the next restart or reload;
  `scripts/seed_prompts.py` and direct edits are both supported.
- Each bucket `name` is its tagging node's name: human-readable, unique per
  namespace, and the key used to look up its prompt. `validator` is reserved.
