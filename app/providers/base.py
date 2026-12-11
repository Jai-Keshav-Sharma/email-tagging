from abc import ABC, abstractmethod

from app.schemas import CandidateTag, Email, ScoredTag
from app.tenant_config import BucketConfig


class Provider(ABC):
    """Interface every tagging/validation backend implements."""

    @abstractmethod
    async def tag(
        self,
        node: BucketConfig,
        email: Email,
        template: str,
    ) -> list[ScoredTag]:
        ...

    @abstractmethod
    async def validate(
        self,
        email: Email,
        candidates: list[CandidateTag],
        threshold: float,
        template: str,
    ) -> list[ScoredTag]:
        ...