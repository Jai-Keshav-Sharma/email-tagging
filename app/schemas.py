from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

EmailSource = Literal["gmail", "outlook", "other"]


class Address(BaseModel):
    """A mailbox with an optional display name."""

    name: str = ""
    email: str = Field(min_length=1)


class EmailMessage(BaseModel):
    """One message inside the email thread."""

    model_config = ConfigDict(populate_by_name=True)

    message_id: str | None = None
    internet_message_id: str | None = None
    from_address: Address = Field(alias="from")
    sender: Address | None = None
    to: list[Address] = []
    cc: list[Address] = []
    bcc: list[Address] = []
    reply_to: list[Address] = []
    sent_at: datetime | None = None
    received_at: datetime | None = None
    body_text: str = Field(min_length=1)
    body_html: str | None = None


class Email(BaseModel):
    """Internal: the email passed into the graph and providers."""

    mailbox: str = Field(min_length=1)
    subject: str = ""
    messages: list[EmailMessage] = Field(min_length=1)


class TagRequest(BaseModel):
    """Body of POST /v1/tag."""

    namespace: str = Field(min_length=1)
    source: EmailSource
    mailbox: str = Field(min_length=1)
    message_id: str = Field(min_length=1)
    thread_id: str | None = None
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
    description: str | None = None


class TagResponse(BaseModel):
    run_id: str
    tags: list[Tag]
