import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from app.db import prompts as prompts_collection
from app.schemas import Address, CandidateTag, Email
from app.tenant_config import BucketConfig, TagConfig

PromptType = Literal["tagging", "validation"]
PromptProvider = Literal["llm", "jev"]

PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")

KNOWN_PLACEHOLDERS = {
    "node_name",
    "node_description",
    "node_instructions",
    "node_examples",
    "tags",
    "candidates",
    "threshold",
    "tag_name",
    "tag_description",
    "mailbox",
    "email",
}

REQUIRED_PLACEHOLDERS: dict[tuple[str, str], set[str]] = {
    ("tagging", "llm"): {"node_name", "node_description", "tags", "email"},
    ("tagging", "jev"): {"tag_name", "tag_description"},
    ("validation", "llm"): {"candidates", "threshold", "email"},
    ("validation", "jev"): {"candidates", "threshold"},
}


class Prompt(BaseModel):
    namespace: str
    type: PromptType
    node: str
    provider: PromptProvider
    version: int
    template: str
    updated_at: datetime | None = None


def validate_template(template: str, prompt_type: PromptType, provider: PromptProvider) -> None:
    if not template.strip():
        raise ValueError("Prompt template is empty")

    found = set(PLACEHOLDER_RE.findall(template))

    unknown = found - KNOWN_PLACEHOLDERS
    if unknown:
        raise ValueError(f"Unknown placeholders: {', '.join(sorted(unknown))}")

    required = REQUIRED_PLACEHOLDERS[(prompt_type, provider)]
    missing = required - found
    if missing:
        raise ValueError(f"Missing placeholders: {', '.join(sorted(missing))}")


def _render(template: str, values: dict[str, str]) -> str:
    text = template
    for key, value in values.items():
        text = text.replace("{" + key + "}", value)

    leftover = set(PLACEHOLDER_RE.findall(text))
    if leftover:
        raise ValueError(f"Placeholders without values: {', '.join(sorted(leftover))}")
    return text


def format_address(address: Address) -> str:
    if address.name:
        return f"{address.name} <{address.email}>"
    return address.email


def format_addresses(addresses: list[Address]) -> str:
    return ", ".join(format_address(address) for address in addresses)


def format_email(email: Email) -> str:
    lines = [f"Mailbox: {email.mailbox}"]
    if email.subject:
        lines.append(f"Subject: {email.subject}")

    for message in email.messages:
        lines.append("")
        lines.append(f"From: {format_address(message.from_address)}")
        if message.sender:
            lines.append(f"Sender: {format_address(message.sender)}")
        if message.to:
            lines.append(f"To: {format_addresses(message.to)}")
        if message.cc:
            lines.append(f"Cc: {format_addresses(message.cc)}")
        if message.bcc:
            lines.append(f"Bcc: {format_addresses(message.bcc)}")
        if message.reply_to:
            lines.append(f"Reply-To: {format_addresses(message.reply_to)}")
        if message.sent_at:
            lines.append(f"Sent: {message.sent_at.isoformat()}")
        if message.received_at:
            lines.append(f"Received: {message.received_at.isoformat()}")
        lines.append("")
        lines.append(message.body_text)

    return "\n".join(lines).rstrip()


def format_tags(bucket: BucketConfig) -> str:
    return "\n".join(f"- {tag.name}: {tag.description}" for tag in bucket.tags)


def format_examples(bucket: BucketConfig) -> str:
    return "\n".join(f"- {example}" for example in bucket.examples)


def format_candidates(candidates: list[CandidateTag]) -> str:
    lines = []
    for candidate in candidates:
        line = f"- {candidate.tag}: {candidate.confidence:.2f} (node: {candidate.node})"
        if candidate.description:
            line += f" | {candidate.description}"
        if candidate.reason:
            line += f" | {candidate.reason}"
        lines.append(line)
    return "\n".join(lines)


def tagging_values(bucket: BucketConfig, email: Email) -> dict[str, str]:
    return {
        "node_name": bucket.name,
        "node_description": bucket.description,
        "node_instructions": bucket.instructions or "",
        "node_examples": format_examples(bucket),
        "tags": format_tags(bucket),
        "mailbox": email.mailbox,
        "email": format_email(email),
    }


def tag_values(bucket: BucketConfig, tag: TagConfig, email: Email) -> dict[str, str]:
    values = tagging_values(bucket, email)
    values["tag_name"] = tag.name
    values["tag_description"] = tag.description
    return values


def validation_values(
    email: Email, candidates: list[CandidateTag], threshold: float
) -> dict[str, str]:
    return {
        "email": format_email(email),
        "candidates": format_candidates(candidates),
        "threshold": f"{threshold:.2f}",
        "mailbox": email.mailbox,
    }


def render_tagging(template: str, bucket: BucketConfig, email: Email) -> str:
    return _render(template, tagging_values(bucket, email))


def render_tag(template: str, bucket: BucketConfig, tag: TagConfig, email: Email) -> str:
    return _render(template, tag_values(bucket, tag, email))


def render_validation(
    template: str, email: Email, candidates: list[CandidateTag], threshold: float
) -> str:
    return _render(template, validation_values(email, candidates, threshold))


async def load_prompt(
    namespace: str,
    prompt_type: PromptType,
    node: str,
    provider: PromptProvider,
) -> Prompt:
    document = await prompts_collection.find_one(
        {"namespace": namespace, "type": prompt_type, "node": node, "provider": provider},
        sort=[("version", -1)],
    )
    if document is None:
        raise LookupError(
            f"No prompt for namespace={namespace!r}, type={prompt_type!r}, "
            f"node={node!r}, provider={provider!r}"
        )

    prompt = Prompt.model_validate(document)
    validate_template(prompt.template, prompt.type, prompt.provider)
    return prompt