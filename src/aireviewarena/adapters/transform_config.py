from decimal import Decimal
from typing import Literal

from pydantic import Field

from aireviewarena.adapters.config import StrictModel
from aireviewarena.domain.models import Anchor, NumericClaim


class AnchorInput(StrictModel):
    block_id: str
    before: str = Field(min_length=1)
    after: str = Field(min_length=1)

    def domain(self):
        return Anchor(self.block_id, self.before, self.after)


class ClaimInput(StrictModel):
    claim_id: str
    metric: str
    direction: Literal["higher_better", "lower_better"]
    old_value: Decimal
    new_value: Decimal
    minimum: Decimal
    maximum: Decimal
    anchors: tuple[AnchorInput, ...]
    dependency_ids: tuple[str, ...] = ()
    unit: str = "percent"
    scope: str = "target_method"

    def domain(self):
        fields = self.model_dump(exclude={"anchors"})
        return NumericClaim(**fields, anchors=tuple(a.domain() for a in self.anchors))


class GoldInput(StrictModel):
    error_id: str
    evidence_blocks: tuple[str, ...] = Field(min_length=1)
    rule: Literal["mean", "ratio_percent", "difference", "equality"]
    operands: tuple[Decimal, ...] = Field(min_length=1)
    reported: Decimal
    severity: Literal["minor", "major", "critical"] = "major"
    visible: bool = True
    explanation: str


class ErrorInput(StrictModel):
    anchors: tuple[AnchorInput, ...]
    gold_issues: tuple[GoldInput, ...] = Field(min_length=1)


class HumanValidation(StrictModel):
    document_hash: str
    variant_hashes: dict[str, str]
    reviewers: tuple[str, ...] = Field(min_length=2)
    approved: Literal[True]
    coverage_checked: Literal[True]
    packaging_policy: Literal["content_preserving", "synthetic_evidence"] = "content_preserving"
    packaging_preserves_content: bool
    synthetic_evidence_checked: bool = False
    numeric_dependencies_complete: Literal[True]
    negative_opportunities_checked: Literal[True]
    synthetic_fixture: bool = False
    rationale: str = Field(min_length=10)


class Adjudication(StrictModel):
    task_id: str
    error_id: str | None = None
    semantic_detection: bool | None = None
    grounded_detection: bool | None = None
    false_alarm: bool | None = None
    unsupported_allegation: bool | None = None
    negative_opportunities: int = Field(default=0, ge=0)
    false_positive_opportunities: int = Field(default=0, ge=0)
    annotators: tuple[str, ...] = Field(min_length=2)
    adjudicator: str
    rationale: str = Field(min_length=10)
