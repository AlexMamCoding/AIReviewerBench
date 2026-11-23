"""Reviewed local entry points. Register additional packages here for the CLI."""

from rebuttal.skills.examples import author_evidence, reviewer_question

PACKAGES = (
    ("author_evidence.json", author_evidence),
    ("reviewer_question.json", reviewer_question),
)
