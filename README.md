# Email Tagging

Multi-tenant, config-driven email tagging service built with LangGraph, FastAPI and MongoDB.

Tenant configs live in MongoDB. Every bucket in a tenant config becomes one tagging node; all buckets tag the email in parallel, then a validator node removes weak or incorrect tags.

See [DESIGN.md](DESIGN.md) for the full design.

## Setup

```bash
uv sync
cp .env.example .env   # then fill in values
```

Requires Python 3.12+ (uv manages the environment from `.python-version`).
