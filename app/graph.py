from dataclasses import dataclass

from langchain_core.exceptions import (
    ModelAPIError,
    ModelConnectionError,
    ModelRateLimitError,
    ModelTimeoutError,
)
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import RetryPolicy

from app.nodes import GraphState, make_bucket_node, make_validator_node
from app.prompts import PromptProvider, load_prompt
from app.providers.base import Provider
from app.providers.jev import JevProvider
from app.providers.llm import LLMProvider
from app.tenant_config import TenantConfig

RETRY_POLICY = RetryPolicy(
    max_attempts=3,
    retry_on=(
        ModelRateLimitError,
        ModelConnectionError,
        ModelTimeoutError,
        ModelAPIError,
    ),
)


@dataclass(frozen=True)
class BuiltGraph:
    namespace: str
    graph: CompiledStateGraph
    spec: dict


def _make_tagging_provider(config: TenantConfig) -> Provider:
    if config.tagging.provider == "jev":
        return JevProvider(config.tagging)
    return LLMProvider(config.tagging)


async def build_graph(config: TenantConfig) -> BuiltGraph:
    namespace = config.namespace

    prompt_provider: PromptProvider = (
        "jev" if config.tagging.provider == "jev" else "llm"
    )

    prompt_versions: dict[str, int] = {}
    bucket_templates: dict[str, str] = {}

    for bucket in config.buckets:
        prompt = await load_prompt(namespace, "tagging", bucket.name, prompt_provider)
        prompt_versions[bucket.name] = prompt.version
        bucket_templates[bucket.name] = prompt.template

    validation_prompt = await load_prompt(namespace, "validation", "validator", "llm")
    prompt_versions["validator"] = validation_prompt.version

    tagging_provider = _make_tagging_provider(config)
    validation_provider = LLMProvider(config.validation)

    builder = StateGraph(GraphState).set_node_defaults(retry_policy=RETRY_POLICY)

    for bucket in config.buckets:
        builder.add_node(
            bucket.name,
            make_bucket_node(bucket, tagging_provider, bucket_templates[bucket.name]),
        )
        builder.add_edge(START, bucket.name)

    builder.add_node(
        "validator",
        make_validator_node(
            validation_provider,
            config.threshold,
            validation_prompt.template,
        ),
    )
    builder.add_edge([bucket.name for bucket in config.buckets], "validator")
    builder.add_edge("validator", END)

    graph = builder.compile()
    spec = {
        "nodes": [bucket.model_dump(mode="json") for bucket in config.buckets],
        "prompt_versions": prompt_versions,
        "tagging": config.tagging.model_dump(mode="json"),
        "validation": config.validation.model_dump(mode="json"),
        "threshold": config.threshold,
    }
    return BuiltGraph(namespace=namespace, graph=graph, spec=spec)
