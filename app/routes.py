import time
import uuid
from datetime import datetime, timezone
from typing import Annotated

import yaml
from fastapi import APIRouter, Depends, Request, Security
from pydantic import BaseModel, Field

from app.auth import require_admin_key, require_api_key
from app.db import save_run
from app.errors import api_error
from app.graph_registry import BuildResult, GraphRegistry, TenantNotFoundError
from app.schemas import Email, Tag, TagRequest, TagResponse
from app.tenant_config import TenantConfig, parse_config

TENANT_CONFIG_SCHEMA = TenantConfig.model_json_schema()
TENANT_CONFIG_OPENAPI = {
    "requestBody": {
        "required": True,
        "content": {
            "application/json": {"schema": TENANT_CONFIG_SCHEMA},
            "application/yaml": {"schema": TENANT_CONFIG_SCHEMA},
        },
    }
}


class NamespaceRequest(BaseModel):
    namespace: str = Field(min_length=1)


def get_registry(request: Request) -> GraphRegistry:
    return request.app.state.registry


RegistryDep = Annotated[GraphRegistry, Depends(get_registry)]

v1_router = APIRouter(
    prefix="/v1",
    tags=["v1"],
    dependencies=[Security(require_api_key)],
)
admin_router = APIRouter(
    prefix="/admin",
    tags=["admin"],
    dependencies=[Security(require_admin_key)],
)


def _build_result_dict(result: BuildResult) -> dict:
    return {
        "namespace": result.namespace,
        "graph_version": result.graph_version,
        "status": result.status,
        "error": result.error,
    }


@v1_router.post("/tag", response_model=TagResponse)
async def tag_email(payload: TagRequest, registry: RegistryDep) -> TagResponse:
    """Tag one email thread using the tenant's loaded graph."""
    cached = registry.get(payload.namespace)
    if cached is None:
        raise api_error(
            404,
            "tenant_not_found",
            f"Tenant {payload.namespace!r} is not loaded",
        )

    email = Email(
        mailbox=payload.mailbox,
        subject=payload.subject,
        messages=payload.messages,
    )
    run_id = uuid.uuid4().hex
    created_at = datetime.now(timezone.utc)
    base_run = {
        "run_id": run_id,
        "namespace": payload.namespace,
        "graph_version": cached.version,
        "source": payload.source,
        "mailbox": payload.mailbox,
        "message_id": payload.message_id,
        "thread_id": payload.thread_id,
        "subject": payload.subject,
        "messages": [
            message.model_dump(by_alias=True, mode="json")
            for message in payload.messages
        ],
        "tagging": cached.spec["tagging"],
        "validation": cached.spec["validation"],
        "created_at": created_at,
    }

    started = time.perf_counter()
    try:
        state = await cached.graph.ainvoke({"email": email})
    except Exception as exc:
        total_ms = round((time.perf_counter() - started) * 1000, 1)
        await save_run(
            {
                **base_run,
                "candidates": [],
                "final_tags": [],
                "timings_ms": {"total": total_ms},
                "error": f"{type(exc).__name__}: {exc}",
            }
        )
        raise api_error(502, "tagging_failed", "Tagging failed", run_id=run_id) from exc

    total_ms = round((time.perf_counter() - started) * 1000, 1)
    timings_ms = {**state["timings_ms"], "total": total_ms}
    await save_run(
        {
            **base_run,
            "candidates": [item.model_dump(mode="json") for item in state["candidates"]],
            "final_tags": [item.model_dump(mode="json") for item in state["tags"]],
            "timings_ms": timings_ms,
            "error": None,
        }
    )
    return TagResponse(
        run_id=run_id,
        tags=[Tag(tag=item.tag, confidence=item.confidence) for item in state["tags"]],
    )


@admin_router.post("/tenants", openapi_extra=TENANT_CONFIG_OPENAPI)
async def upsert_tenant(request: Request, registry: RegistryDep) -> dict:
    """Create or update a tenant from a JSON or YAML config body."""
    try:
        raw = (await request.body()).decode("utf-8")
        config = parse_config(raw, request.headers.get("content-type", ""))
    except (ValueError, yaml.YAMLError) as exc:
        raise api_error(400, "invalid_tenant_config", str(exc)) from exc

    return _build_result_dict(await registry.upsert_tenant(config))


@admin_router.post("/tenant/delete")
async def delete_tenant(payload: NamespaceRequest, registry: RegistryDep) -> dict:
    """Delete a tenant and unload its cached graph."""
    if not await registry.delete_tenant(payload.namespace):
        raise api_error(
            404,
            "tenant_not_found",
            f"Tenant {payload.namespace!r} not found",
        )
    return {"namespace": payload.namespace, "deleted": True}


@admin_router.post("/tenant/reload")
async def reload_tenant(payload: NamespaceRequest, registry: RegistryDep) -> dict:
    """Rebuild one tenant from its stored config."""
    try:
        result = await registry.reload_tenant(payload.namespace)
    except TenantNotFoundError as exc:
        raise api_error(404, "tenant_not_found", str(exc)) from exc
    return _build_result_dict(result)


@admin_router.post("/reload")
async def reload_all(registry: RegistryDep) -> list[dict]:
    """Rebuild all tenants."""
    results = await registry.reload_all()
    return [_build_result_dict(result) for result in results]


@admin_router.get("/tenants")
async def list_tenants(registry: RegistryDep) -> list[dict]:
    """List tenants with status and active cached graph version."""
    return await registry.list_tenants()
