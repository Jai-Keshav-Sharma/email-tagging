import json
from typing import Literal

import yaml
from pydantic import BaseModel, Field, ValidationError, model_validator

ProviderName = Literal["jev", "openai", "anthropic", "gemini"]


class TagConfig(BaseModel):
    name: str = Field(min_length=1)
    description: str = Field(min_length=1)


class BucketConfig(BaseModel):
    name: str = Field(min_length=1)
    description: str = Field(min_length=1)
    instructions: str | None = None
    examples: list[str] = []
    tags: list[TagConfig] = Field(min_length=1)

    @model_validator(mode="after")
    def tag_names_unique(self):
        names = [tag.name for tag in self.tags]
        if len(names) != len(set(names)):
            raise ValueError("tag names must be unique within a bucket")
        return self


class ProviderConfig(BaseModel):
    provider: ProviderName
    model: str = Field(min_length=1)


class TenantConfig(BaseModel):
    namespace: str = Field(min_length=1)
    tagging: ProviderConfig
    validation: ProviderConfig
    threshold: float = Field(default=0.3, ge=0.0, le=1.0)
    buckets: list[BucketConfig] = Field(min_length=1)

    @model_validator(mode="after")
    def bucket_names_valid(self):
        names = [bucket.name for bucket in self.buckets]
        if "validator" in names:
            raise ValueError("'validator' is a reserved node name")
        if len(names) != len(set(names)):
            raise ValueError("bucket names must be unique within a namespace")
        return self

    @model_validator(mode="after")
    def validation_provider_supported(self):
        if self.validation.provider == "jev":
            raise ValueError("Jev is not supported as a validation provider")
        return self


def parse_config(raw: str, content_type: str) -> TenantConfig:
    if "yaml" in content_type.lower():
        data = yaml.safe_load(raw)
    else:
        data = json.loads(raw)

    if data is None:
        raise ValueError("Config body is empty")

    return TenantConfig.model_validate(data)