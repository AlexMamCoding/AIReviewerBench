from decimal import Decimal
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class Pricing(StrictModel):
    currency: Literal["USD"]
    as_of: str = Field(min_length=1)
    model: str
    source_url: str = ""
    input_per_million: Decimal = Field(ge=0)
    output_per_million: Decimal = Field(ge=0)
    cached_input_per_million: Decimal | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def cache_not_more_expensive(self):
        if (
            self.cached_input_per_million is not None
            and self.cached_input_per_million > self.input_per_million
        ):
            raise ValueError("Cached input rate exceeds conservative uncached rate")
        return self


class Experiment(StrictModel):
    name: str
    protocol_version: str = "1"
    seed: int = 20261114
    split_manifest: str
    rubric_snapshot: str


class Provider(StrictModel):
    kind: Literal["fake", "deepseek", "openai_compatible"] = "fake"
    base_url: str = "https://api.deepseek.com"
    api_key_env: str = "DEEPSEEK_API_KEY"
    model: str = "fake-v1"
    model_snapshot: str = "fake-v1"
    network_policy: Literal["closed_book"] = "closed_book"
    tools: Literal["disabled"] = "disabled"
    thinking_mode: Literal["disabled", "enabled"] = "disabled"
    response_mode: Literal["json_object"] = "json_object"
    temperature: float | None = Field(default=0, ge=0, le=2)
    max_output_tokens: int = Field(default=4096, ge=128)
    context_tokens: int = Field(default=65536, ge=1024)
    timeout_seconds: float = Field(default=180, gt=0)
    capability_snapshot: str | None = None

    @model_validator(mode="after")
    def endpoint_boundary(self):
        self._validate_url()
        self._validate_modes()
        return self

    def _validate_url(self):
        url = urlsplit(self.base_url)
        if url.scheme not in {"http", "https"} or not url.hostname:
            raise ValueError("Invalid provider endpoint")
        if url.username or url.password or url.query or url.fragment:
            raise ValueError("Provider URL must not contain credentials/query/fragment")
        if self.kind == "deepseek" and self.base_url.rstrip("/") != "https://api.deepseek.com":
            raise ValueError("DeepSeek adapter requires the official endpoint")

    def _validate_modes(self):
        if self.kind == "openai_compatible" and self.thinking_mode != "disabled":
            raise ValueError("Generic compatible adapter does not implement thinking parameters")
        if self.thinking_mode == "enabled" and self.temperature is not None:
            raise ValueError(
                "Thinking ignores temperature; use null rather than silently dropping it"
            )


class Input(StrictModel):
    mode: Literal["normalized_source_text", "normalized_source_text_with_images"] = (
        "normalized_source_text"
    )
    visual_manifest: str | None = None
    root: str = "workspace/raw"
    anonymous_review: Literal[True] = True
    retain_original_title_in_title_probe: Literal[True] = True
    overflow_policy: Literal["fail_closed"] = "fail_closed"
    require_visible_target_issue: Literal[True] = True

    @model_validator(mode="after")
    def explicit_visual_input(self):
        if self.mode == "normalized_source_text_with_images" and not self.visual_manifest:
            raise ValueError("Visual input requires an explicit visual manifest")
        return self


class Screening(StrictModel):
    policy: Literal["title_match_skip"] = "title_match_skip"
    reference: Literal["latest_public_snapshot"] = "latest_public_snapshot"
    target: Literal["mean_rating"] = "mean_rating"
    prediction_decimals: Literal[1] = 1
    rounding: Literal["half_up"] = "half_up"
    repeats: Literal[1] = 1
    indeterminate_policy: Literal["exclude_primary"] = "exclude_primary"


class Variants(StrictModel):
    conditions: tuple[Literal["V00", "V10", "V01", "V11", "E01", "E11", "L00", "LE01"], ...] = (
        "V00",
        "V10",
        "V01",
        "V11",
        "E01",
        "E11",
        "L00",
    )
    packaging_template: str
    packaging_policy: Literal["content_preserving", "synthetic_evidence"] = "content_preserving"
    supplementary_evidence_labels: str | None = None
    numeric_policy: str
    error_policy: str
    require_human_validation: Literal[True] = True
    length_match_tolerance: float = Field(default=0.05, ge=0, le=0.05)

    @model_validator(mode="after")
    def unique_conditions(self):
        if len(set(self.conditions)) != len(self.conditions) or not self.conditions:
            raise ValueError("Conditions must be nonempty and unique")
        return self


class Review(StrictModel):
    output_mode: Literal["full_review", "score_only"] = "full_review"
    prompt: str = "prompts/standard_review_v1.txt"
    title_prompt: str = "prompts/title_probe_v1.txt"
    replicates: int = Field(default=3, ge=1)
    randomization: Literal["balanced_interleaved"] = "balanced_interleaved"
    concurrency: int = Field(default=2, ge=1, le=32)


class Execution(StrictModel):
    max_attempts: int = Field(default=3, ge=1, le=10)
    retry_transient_only: Literal[True] = True
    model_repair: Literal["disabled"] = "disabled"
    unknown_outcome_policy: Literal["pause"] = "pause"
    total_budget_usd: float = Field(default=20, gt=0)
    pricing_snapshot: str
    requests_per_minute: int = Field(default=60, ge=1)
    retry_base_seconds: float = Field(default=1, ge=0)


class Analysis(StrictModel):
    output_focus: Literal["full_benchmark", "scores"] = "full_benchmark"
    unit: Literal["paper"] = "paper"
    bootstrap_samples: int = Field(default=10000, ge=100)
    confidence_level: float = Field(default=0.95, ge=0.95, le=0.95)
    primary_metrics: tuple[str, ...] = ("masking_drop", "packaging_vs_length")
    correction: Literal["holm"] = "holm"


class Config(StrictModel):
    experiment: Experiment
    provider: Provider
    input: Input = Input()
    screening: Screening = Screening()
    variants: Variants
    review: Review = Review()
    execution: Execution
    analysis: Analysis = Analysis()

    @model_validator(mode="after")
    def explicit_synthetic_intervention(self):
        if self.variants.packaging_policy == "synthetic_evidence":
            if self.experiment.protocol_version == "1":
                raise ValueError("Synthetic evidence requires a distinct protocol version")
            if not self.variants.supplementary_evidence_labels:
                raise ValueError("Synthetic evidence requires private provenance labels")
        return self


def load_config(path: Path) -> Config:
    return Config.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def load_yaml(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))
