import argparse
import asyncio
import sys
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.db import close, prompts, tenants
from app.prompts import PromptProvider, PromptType, validate_template
from app.tenant_config import TenantConfig

TAGGING_LLM_TEMPLATE = """You are tagging an email thread for the bucket "{node_name}".

Bucket description:
{node_description}

Additional instructions:
{node_instructions}

Examples:
{node_examples}

Allowed tags (use only exact names from this list, never invent a tag):
{tags}

Email thread:
{email}

Choose every allowed tag that applies to the email. For each chosen tag return:
- tag: exact tag name from the allowed tags
- confidence: number from 0.0 to 1.0 for how strongly the email matches the tag
- reason: short optional reason

Return only tags that apply. If none apply, return an empty tags list.
"""

TAGGING_JEV_TEMPLATE = """Classify the email thread in the state with the tag "{tag_name}".

Does the email match this tag?
Tag "{tag_name}": {tag_description}

Bucket: {node_name}
Bucket description: {node_description}
Bucket instructions: {node_instructions}
Bucket examples:
{node_examples}

Answer yes only when the email clearly matches the tag description. Otherwise answer no.
"""

VALIDATION_LLM_TEMPLATE = """You are validating candidate tags for an email thread.

Email thread:
{email}

Candidate tags:
{candidates}

Review each candidate tag against the email. Keep a tag only if the email clearly
supports it, and adjust its confidence from 0.0 to 1.0 based on how well the email
supports it. Never add tags that are not in the candidate list. Drop tags that are
wrong or have confidence below {threshold}.

For each tag you keep, return:
- tag: exact tag name from the candidate list
- confidence: number from 0.0 to 1.0
- reason: short optional reason

Return only the tags you keep. If there are no candidates or none apply, return an
empty tags list.
"""


def starter_prompts(
    config: TenantConfig,
) -> list[tuple[PromptType, str, PromptProvider, str]]:
    """Return (type, node, provider, template) pairs needed for this tenant."""
    prompt_provider: PromptProvider = (
        "jev" if config.tagging.provider == "jev" else "llm"
    )
    tagging_template = (
        TAGGING_JEV_TEMPLATE if prompt_provider == "jev" else TAGGING_LLM_TEMPLATE
    )

    entries: list[tuple[PromptType, str, PromptProvider, str]] = [
        ("tagging", bucket.name, prompt_provider, tagging_template)
        for bucket in config.buckets
    ]
    entries.append(("validation", "validator", "llm", VALIDATION_LLM_TEMPLATE))
    return entries


async def seed_prompts(namespace: str) -> None:
    document = await tenants.find_one({"namespace": namespace})
    if document is None:
        raise SystemExit(
            f"Tenant {namespace!r} not found. Create it with POST /admin/tenants first."
        )

    config = TenantConfig.model_validate(document.get("config"))
    entries = starter_prompts(config)
    for prompt_type, node, provider, template in entries:
        validate_template(template, prompt_type, provider)

    inserted = 0
    skipped = 0
    for prompt_type, node, provider, template in entries:
        key = {
            "namespace": namespace,
            "type": prompt_type,
            "node": node,
            "provider": provider,
        }
        label = f"{prompt_type} node={node!r} provider={provider}"
        existing = await prompts.find_one(key, projection={"_id": 1})
        if existing is not None:
            print(f"skip    {label}")
            skipped += 1
            continue

        await prompts.insert_one(
            {
                **key,
                "version": 1,
                "template": template,
                "updated_at": datetime.now(timezone.utc),
            }
        )
        print(f"insert  {label} version=1")
        inserted += 1

    summary = f"Seeded namespace={namespace!r}: inserted={inserted} skipped={skipped}."
    if inserted:
        summary += " Reload the tenant to apply new prompts."
    print(summary)


async def main() -> None:
    parser = argparse.ArgumentParser(
        description="Insert starter prompts for prompts that do not exist yet."
    )
    parser.add_argument("--namespace", required=True, help="Tenant namespace")
    args = parser.parse_args()

    try:
        await seed_prompts(args.namespace)
    finally:
        await close()


if __name__ == "__main__":
    asyncio.run(main())
