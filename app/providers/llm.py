import asyncio

from langchain.chat_models import init_chat_model
from pydantic import BaseModel, Field

from app.prompts import render_tagging, render_validation
from app.providers.base import Provider
from app.schemas import CandidateTag, Email, ScoredTag
from app.settings import settings
from app.tenant_config import BucketConfig, ProviderConfig

TIMEOUT_SECONDS = 60.0

MODEL_PROVIDERS = {
    "openai": "openai",
    "anthropic": "anthropic",
    "gemini": "google_genai",
}


class TagOutput(BaseModel):
    tag: str = Field(min_length=1)
    confidence: float = Field(ge=0.0, le=1.0)
    reason: str | None = None


class TaggingOutput(BaseModel):
    tags: list[TagOutput] = []


class ValidationOutput(BaseModel):
    tags: list[TagOutput] = []


def _api_key(provider: str) -> str:
    keys = {
        "openai": settings.openai_api_key,
        "anthropic": settings.anthropic_api_key,
        "gemini": settings.gemini_api_key,
    }
    key = keys[provider]
    if not key:
        raise ValueError(f"No API key configured for provider {provider!r}")
    return key


class LLMProvider(Provider):
    """Tagging and validation through a generative chat model."""

    def __init__(self, config: ProviderConfig) -> None:
        if config.provider not in MODEL_PROVIDERS:
            raise ValueError(f"Unsupported LLM provider: {config.provider!r}")

        model = init_chat_model(
            model=config.model,
            model_provider=MODEL_PROVIDERS[config.provider],
            api_key=_api_key(config.provider),
            max_retries=0,  # retries are handled once at the graph node level
        )
        self._tagger = model.with_structured_output(TaggingOutput)
        self._validator = model.with_structured_output(ValidationOutput)

    async def tag(
        self,
        node: BucketConfig,
        email: Email,
        template: str,
    ) -> list[ScoredTag]:
        prompt = render_tagging(template, node, email)
        result: TaggingOutput = await asyncio.wait_for(
            self._tagger.ainvoke(prompt), TIMEOUT_SECONDS
        )
        return [
            ScoredTag(tag=tag.tag, confidence=tag.confidence, reason=tag.reason or None)
            for tag in result.tags
        ]

    async def validate(
        self,
        email: Email,
        candidates: list[CandidateTag],
        threshold: float,
        template: str,
    ) -> list[ScoredTag]:
        prompt = render_validation(template, email, candidates, threshold)
        result: ValidationOutput = await asyncio.wait_for(
            self._validator.ainvoke(prompt), TIMEOUT_SECONDS
        )
        return [
            ScoredTag(tag=tag.tag, confidence=tag.confidence, reason=tag.reason or None)
            for tag in result.tags
        ]
