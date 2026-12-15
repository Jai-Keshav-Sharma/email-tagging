import operator
import time
from collections.abc import Awaitable, Callable
from typing import Annotated, TypedDict

from app.providers.base import Provider
from app.schemas import CandidateTag, Email, ScoredTag
from app.tenant_config import BucketConfig


def merge_timings(left: dict[str, float], right: dict[str, float]) -> dict[str, float]:
    """Keep the slowest value per phase: buckets run in parallel, so we take max."""
    merged = dict(left)
    for key, value in right.items():
        merged[key] = max(merged.get(key, 0.0), value)
    return merged


class GraphState(TypedDict):
    email: Email
    candidates: Annotated[list[CandidateTag], operator.add]
    timings_ms: Annotated[dict[str, float], merge_timings]
    tags: list[ScoredTag]


Node = Callable[[GraphState], Awaitable[dict]]


def make_bucket_node(
    bucket: BucketConfig,
    provider: Provider,
    template: str,
) -> Node:
    descriptions = {tag.name: tag.description for tag in bucket.tags}

    async def run(state: GraphState) -> dict:
        started = time.perf_counter()
        scored = await provider.tag(bucket, state["email"], template)
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)

        candidates = [
            CandidateTag(
                node=bucket.name,
                tag=item.tag,
                confidence=item.confidence,
                reason=item.reason,
                description=descriptions.get(item.tag),
            )
            for item in scored
        ]
        return {
            "candidates": candidates,
            "timings_ms": {"tagging": elapsed_ms},
        }

    return run


def make_validator_node(
    provider: Provider,
    threshold: float,
    template: str,
) -> Node:
    async def run(state: GraphState) -> dict:
        started = time.perf_counter()
        validated = await provider.validate(
            state["email"],
            state["candidates"],
            threshold,
            template,
        )
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)

        tags = [tag for tag in validated if tag.confidence >= threshold]
        return {
            "tags": tags,
            "timings_ms": {"validation": elapsed_ms},
        }

    return run
