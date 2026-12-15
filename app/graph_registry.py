import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timezone

from langgraph.graph.state import CompiledStateGraph

from app.db import graphs as graphs_collection
from app.db import tenants as tenants_collection
from app.graph import build_graph
from app.tenant_config import TenantConfig

logger = logging.getLogger(__name__)


class TenantNotFoundError(LookupError):
    pass


@dataclass(frozen=True)
class CachedGraph:
    namespace: str
    version: int
    graph: CompiledStateGraph
    spec: dict


@dataclass(frozen=True)
class BuildResult:
    namespace: str
    graph_version: int
    status: str
    error: str | None


def _error_text(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"


class GraphRegistry:
    def __init__(self) -> None:
        self._cache: dict[str, CachedGraph] = {}
        self._lock = asyncio.Lock()

    def get(self, namespace: str) -> CachedGraph | None:
        return self._cache.get(namespace)

    async def load_all(self) -> list[BuildResult]:
        async with self._lock:
            self._cache.clear()
            return await self._reload_all_locked()

    async def reload_all(self) -> list[BuildResult]:
        async with self._lock:
            return await self._reload_all_locked()

    async def upsert_tenant(self, config: TenantConfig) -> BuildResult:
        namespace = config.namespace
        async with self._lock:
            now = datetime.now(timezone.utc)
            await tenants_collection.find_one_and_update(
                {"namespace": namespace},
                {
                    "$set": {
                        "config": config.model_dump(mode="json"),
                        "updated_at": now,
                    },
                    "$inc": {"config_version": 1},
                },
                upsert=True,
            )
            return await self._rebuild_locked(namespace, config)

    async def reload_tenant(self, namespace: str) -> BuildResult:
        async with self._lock:
            document = await tenants_collection.find_one({"namespace": namespace})
            if document is None:
                raise TenantNotFoundError(f"Tenant {namespace!r} not found")
            return await self._rebuild_document_locked(document)

    async def delete_tenant(self, namespace: str) -> bool:
        async with self._lock:
            result = await tenants_collection.delete_one({"namespace": namespace})
            existed = result.deleted_count > 0
            cached = self._cache.pop(namespace, None)
            return existed or cached is not None

    async def list_tenants(self) -> list[dict]:
        documents = []
        async for document in tenants_collection.find({}).sort("namespace", 1):
            document.pop("_id", None)
            cached = self._cache.get(document["namespace"])
            document["active_graph_version"] = cached.version if cached else None
            documents.append(document)
        return documents

    async def _reload_all_locked(self) -> list[BuildResult]:
        documents = [
            document
            async for document in tenants_collection.find({}).sort("namespace", 1)
        ]
        namespaces = {document["namespace"] for document in documents}
        for stale in set(self._cache) - namespaces:
            self._cache.pop(stale, None)

        results = []
        for document in documents:
            results.append(await self._rebuild_document_locked(document))
        return results

    async def _rebuild_document_locked(self, document: dict) -> BuildResult:
        namespace = document["namespace"]
        try:
            config = TenantConfig.model_validate(document.get("config"))
        except Exception as exc:
            return await self._rebuild_locked(namespace, config_error=_error_text(exc))
        return await self._rebuild_locked(namespace, config)

    async def _rebuild_locked(
        self,
        namespace: str,
        config: TenantConfig | None = None,
        config_error: str | None = None,
    ) -> BuildResult:
        now = datetime.now(timezone.utc)
        version = await self._next_graph_version(namespace)

        if config_error is not None:
            return await self._save_failure_locked(namespace, version, config_error, now)

        try:
            built = await build_graph(config)
        except Exception as exc:
            return await self._save_failure_locked(
                namespace, version, _error_text(exc), now
            )

        await graphs_collection.insert_one(
            {
                "namespace": namespace,
                "version": version,
                "spec": built.spec,
                "status": "loaded",
                "error": None,
                "created_at": now,
            }
        )
        await tenants_collection.update_one(
            {"namespace": namespace},
            {"$set": {"status": "loaded", "error": None, "updated_at": now}},
        )
        self._cache[namespace] = CachedGraph(
            namespace=namespace,
            version=version,
            graph=built.graph,
            spec=built.spec,
        )
        logger.info(
            "Loaded tenant namespace=%s graph_version=%s prompt_versions=%s",
            namespace,
            version,
            built.spec.get("prompt_versions"),
        )
        return BuildResult(
            namespace=namespace,
            graph_version=version,
            status="loaded",
            error=None,
        )

    async def _save_failure_locked(
        self, namespace: str, version: int, error: str, now: datetime
    ) -> BuildResult:
        await graphs_collection.insert_one(
            {
                "namespace": namespace,
                "version": version,
                "spec": None,
                "status": "error",
                "error": error,
                "created_at": now,
            }
        )
        await tenants_collection.update_one(
            {"namespace": namespace},
            {"$set": {"status": "error", "error": error, "updated_at": now}},
        )
        logger.error(
            "Graph build failed namespace=%s graph_version=%s error=%s",
            namespace,
            version,
            error,
        )
        return BuildResult(
            namespace=namespace,
            graph_version=version,
            status="error",
            error=error,
        )

    async def _next_graph_version(self, namespace: str) -> int:
        latest = await graphs_collection.find_one(
            {"namespace": namespace},
            sort=[("version", -1)],
            projection={"version": 1},
        )
        return int(latest["version"]) + 1 if latest else 1
