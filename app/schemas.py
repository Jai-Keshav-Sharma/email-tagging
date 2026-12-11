from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class EmailMessage(BaseModel):
    """One message inside the email thread."""

    model_config = ConfigDict(populate_by_name=True)

    sender: str = Field(alias="from", min_length=1)
    date: datetime | None = None
    body: str = Field(min_length=1)


class Email(BaseModel):
    """Internal: the email passed into the graph and providers."""

    subject: str = ""
    messages: list[EmailMessage] = Field(min_length=1)


class TagRequest(BaseModel):
    """Body of POST /v1/tag."""

    namespace: str = Field(min_length=1)
    message_id: str | None = None
    subject: str = ""
    messages: list[EmailMessage] = Field(min_length=1)


class Tag(BaseModel):
    """A tag with confidence. This is the public API shape."""

    tag: str = Field(min_length=1)
    confidence: float = Field(ge=0.0, le=1.0)


class ScoredTag(Tag):
    """Internal: a tag plus the optional reason a provider gave."""

    reason: str | None = None


class CandidateTag(ScoredTag):
    """Internal: a tag proposed by one tagging node."""

    node: str = Field(min_length=1)


class TagResponse(BaseModel):
    run_id: str
    tags: list[Tag]
