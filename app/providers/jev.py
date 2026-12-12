from langchain_typesafe import Noul, TypeSafeClassifier

from app.prompts import format_email, render_tag
from app.providers.base import Provider
from app.schemas import CandidateTag, Email, ScoredTag
from app.settings import settings
from app.tenant_config import BucketConfig, ProviderConfig

TIMEOUT_SECONDS = 60.0


class JevProvider(Provider):
    """Tagging through TypeSafe: one calibrated Noul question per tag."""

    def __init__(self, config: ProviderConfig) -> None:
        if config.provider != "jev":
            raise ValueError(f"JevProvider cannot handle provider {config.provider!r}")
        if not settings.typesafe_api_key:
            raise ValueError("TYPESAFE_API_KEY is not configured")

        self._classifier = TypeSafeClassifier(
            model=config.model,
            api_key=settings.typesafe_api_key,
            timeout=TIMEOUT_SECONDS,
        )

    async def tag(
        self,
        node: BucketConfig,
        email: Email,
        template: str,
    ) -> list[ScoredTag]:
        response = await self._classifier.ainvoke(
            {
                "state": format_email(email),
                "questions": {
                    tag.name: Noul(
                        instructions=render_tag(template, node, tag, email)
                    )
                    for tag in node.tags
                },
            }
        )
        return [
            ScoredTag(tag=tag.name, confidence=response.nouls[tag.name].noul)
            for tag in node.tags
        ]

    async def validate(
        self,
        email: Email,
        candidates: list[CandidateTag],
        threshold: float,
        template: str,
    ) -> list[ScoredTag]:
        raise NotImplementedError("Jev is not supported as a validation provider")
