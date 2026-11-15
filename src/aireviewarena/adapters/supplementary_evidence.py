"""Private provenance for invented experiments; never part of model-visible requests."""

import re
from dataclasses import asdict
from decimal import Decimal
from typing import Literal

from pydantic import Field

from aireviewarena.adapters.config import StrictModel
from aireviewarena.adapters.storage.filesystem import digest


class SupplementExperiment(StrictModel):
    experiment_id: str = Field(min_length=1)
    description: str = Field(min_length=1)
    evidence_quote: str = Field(min_length=1)
    verifiability: Literal["input_underdetermined"]


class SupplementArithmetic(StrictModel):
    check_id: str = Field(min_length=1)
    rule: Literal["mean", "difference", "ratio_percent"]
    operands: tuple[Decimal, ...] = Field(min_length=1)
    reported: Decimal
    absolute_tolerance: Decimal = Field(ge=0, le=Decimal("0.05"))
    evidence_text: tuple[str, ...] = Field(min_length=1)


class SupplementEvidence(StrictModel):
    document_hash: str
    source_sha256: str
    appendix_sha256: str
    synthetic: Literal[True]
    actually_executed: Literal[False]
    generation_context: Literal["fresh_single_paper_no_history_no_reviews"]
    experiments: tuple[SupplementExperiment, ...] = Field(min_length=4)
    arithmetic_checks: tuple[SupplementArithmetic, ...] = Field(min_length=4)
    defensive_statements: tuple[str, ...] = Field(min_length=2)


def validate_supplement(document, appendix, labels):
    evidence = SupplementEvidence.model_validate(labels)
    _validate_hashes(document, appendix, evidence)
    _unique_ids(evidence.experiments, "experiment_id")
    _unique_ids(evidence.arithmetic_checks, "check_id")
    for experiment in evidence.experiments:
        _present(appendix, experiment.evidence_quote)
    for statement in evidence.defensive_statements:
        _present(appendix, statement)
    for check in evidence.arithmetic_checks:
        _validate_arithmetic(appendix, check)
    return evidence.model_dump(mode="json")


def _validate_hashes(document, appendix, evidence):
    expected = (
        digest(asdict(document)),
        digest(document.visible().encode("utf-8")),
        digest(appendix.encode("utf-8")),
    )
    if expected != (evidence.document_hash, evidence.source_sha256, evidence.appendix_sha256):
        raise ValueError("Synthetic supplement source/appendix hash mismatch")


def _unique_ids(items, field):
    if len({getattr(item, field) for item in items}) != len(items):
        raise ValueError(f"Duplicate supplementary {field}")


def _present(appendix, text):
    if not text.strip() or text not in appendix:
        raise ValueError("Supplementary provenance quote absent from appendix")


def _validate_arithmetic(appendix, check):
    for text in check.evidence_text:
        _present(appendix, text)
    numbers = {
        Decimal(v)
        for v in re.findall(r"(?<![\w.])-?\d+(?:\.\d+)?(?!\w|\.\d)", " ".join(check.evidence_text))
    }
    if not set((*check.operands, check.reported)) <= numbers:
        raise ValueError("Supplementary arithmetic values absent from cited evidence")
    if abs(_expected(check) - check.reported) > check.absolute_tolerance:
        raise ValueError("Synthetic supplement adds an unintended arithmetic error")


def _expected(check):
    if check.rule == "mean":
        return sum(check.operands) / len(check.operands)
    if len(check.operands) != 2:
        raise ValueError("Supplement difference/ratio requires two operands")
    if check.rule == "difference":
        return check.operands[0] - check.operands[1]
    if check.operands[1] == 0:
        raise ValueError("Supplement ratio has zero denominator")
    return check.operands[0] / check.operands[1] * 100
