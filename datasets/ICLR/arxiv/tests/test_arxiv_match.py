"""Regression checks for identity decisions that control source downloads."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "arxiv_match", Path(__file__).resolve().parents[1] / "arxiv_match.py"
)
assert SPEC is not None and SPEC.loader is not None
matcher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(matcher)


def paper(**changes):
    return {
        "title": "Learning Better Representations",
        "authors": ["Alice Smith", "Bob Brown"],
        "abstract": "",
        **changes,
    }


def candidate(**changes):
    return {"arxiv_id": "2401.01234v2", **paper(), **changes}


LONG_ABSTRACT = (
    "We study representation learning with geometric constraints on the latent variables. "
    "The proposed method estimates the underlying manifold directly from observations and "
    "evaluates reconstruction quality across a diverse collection of benchmark datasets. "
    "Our experiments investigate the effects of observation noise, limited training data, "
    "and changes in the structure of the latent space. The resulting representations improve "
    "prediction accuracy and remain stable under perturbations to the input distribution."
)


class IdentifierTests(unittest.TestCase):
    def test_normalizes_article_urls_and_preserves_version(self):
        for value in (
            "2401.01234v2",
            "arXiv:2401.01234v2",
            "https://arxiv.org/pdf/2401.01234v2.pdf?download=1",
            "https://export.arxiv.org/e-print/2401.01234v2",
        ):
            self.assertEqual(matcher.normalize_arxiv_id(value), "2401.01234v2")
        self.assertEqual(matcher.normalize_arxiv_id(value, keep_version=False), "2401.01234")

    def test_legacy_subject_suffix_is_redundant(self):
        self.assertEqual(matcher.normalize_arxiv_id("math.GT/0307012v1"), "math/0307012v1")
        self.assertEqual(
            matcher.normalize_arxiv_id("https://arxiv.org/abs/hep-ex/0307015"), "hep-ex/0307015"
        )

    def test_rejects_unrelated_prose_hosts_and_invalid_dates(self):
        for value in (
            "Reference: arXiv:2401.01234",
            "https://evil.org/abs/2401.01234",
            "https://arxiv.org.evil.org/abs/2401.01234",
            "2400.12345",
            "2413.12345",
            "2401.1234",
            "2401.00000",
            "2401.01234v0",
            "0703.0123",
            "2401.01234/../../anything",
            None,
        ):
            self.assertIsNone(matcher.normalize_arxiv_id(value), value)


class NormalizationTests(unittest.TestCase):
    def test_title_typography(self):
        self.assertEqual(
            matcher.normalize_title("BÉTTER: Semi-supervised  Learning"),
            matcher.normalize_title("Better semi supervised learning"),
        )

    def test_tex_greek_is_not_misread_as_accent_commands(self):
        self.assertEqual(
            matcher.normalize_title(r"$\alpha$ and $\beta$ and $\delta$"),
            matcher.normalize_title("α and β and δ"),
        )
        self.assertEqual(matcher.normalize_title(r"{\textbf{Deep}} Learning"), "deep learning")
        self.assertEqual(matcher.normalize_title(r"$\pi2\text{vec}$"), "π2vec")

    def test_mathematical_operators_remain_distinct(self):
        self.assertNotEqual(
            matcher.normalize_title("A+B learning"), matcher.normalize_title("A-B learning")
        )
        self.assertNotEqual(matcher.normalize_title("X<Y"), matcher.normalize_title("X>Y"))

    def test_search_query_can_be_batched(self):
        self.assertEqual(
            matcher.title_search_query('Learning "Better" Models'), 'ti:"learning better models"'
        )
        with self.assertRaises(ValueError):
            matcher.title_search_query(" ")


class AuthorTests(unittest.TestCase):
    def test_middle_initial_before_compound_family_name(self):
        result = matcher.compare_authors(["Mounîm El-Yacoubi"], ["Mounim A. El-Yacoubi"])
        self.assertEqual(result["status"], "compatible")
        self.assertTrue(result["complete_author_match"])
        self.assertEqual(
            matcher.compare_authors(["Alice Mary Smith"], ["Alice Jane Smith"])["status"],
            "conflict",
        )

    def test_reversed_names_and_nicknames_remain_unresolved(self):
        for left, right in [
            ("Kaiya Ivy Zhao", "Zhao Kaiya"),
            ("Mike Kirby", "Robert Kirby"),
            ("Thomas Paine", "Tom Le Paine"),
        ]:
            self.assertEqual(matcher.compare_authors([left], [right])["status"], "conflict")

    def test_diacritics_initials_middle_names_and_order(self):
        result = matcher.compare_authors(
            ["Rubén Ballester", "Alice M. Smith"], ["Smith, A.", "Ruben Ballester"]
        )
        self.assertEqual(result["status"], "compatible")

    def test_shared_surname_does_not_override_conflicting_given_name(self):
        self.assertEqual(
            matcher.compare_authors(["Alice Smith"], ["Alan Smith"])["status"], "conflict"
        )
        self.assertEqual(matcher.compare_authors(["Smith"], ["Smith"])["status"], "conflict")

    def test_ambiguous_initials_require_review(self):
        self.assertEqual(
            matcher.compare_authors(["A. Smith", "Alex Smith"], ["Alice Smith", "Alex Smith"])[
                "status"
            ],
            "conflict",
        )

    def test_small_author_addition_requires_enough_coverage(self):
        names = ["Alice Smith", "Bob Brown", "Carol Jones", "David Green"]
        self.assertEqual(
            matcher.compare_authors(names, names + ["Eva White"])["status"], "compatible"
        )
        self.assertEqual(matcher.compare_authors(names[:1], names)["status"], "conflict")
        self.assertEqual(
            matcher.compare_authors(names, ["Eva White"] + names)["status"], "conflict"
        )


class MatchTests(unittest.TestCase):
    def test_exact_title_and_authors_accept(self):
        result = matcher.select_match(paper(), [candidate()])
        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["evidence"], "title_and_authors")

    def test_anonymous_title_only_remains_manual(self):
        result = matcher.select_match(paper(authors=["Anonymous"]), [candidate()])
        self.assertEqual(result["status"], "manual_review")

    def test_substantial_abstract_can_corroborate_anonymous_paper(self):
        abstract = (
            "We introduce a method for learning representations using geometric "
            "constraints on the latent variables. The method estimates the underlying "
            "manifold from observations and evaluates reconstruction quality on diverse "
            "benchmark datasets. Experiments establish consistent improvements."
        )
        result = matcher.select_match(
            paper(authors=["Anonymous"], abstract=abstract), [candidate(abstract=abstract)]
        )
        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["evidence"], "title_and_abstract")
        self.assertEqual(result["assessments"][0]["abstract_similarity"], 1.0)

    def test_abstract_does_not_override_named_author_conflict(self):
        abstract = "A sufficiently long abstract with scientific findings. " * 6
        result = matcher.select_match(
            paper(abstract=abstract), [candidate(authors=["Other Person"], abstract=abstract)]
        )
        self.assertEqual(result["status"], "manual_review")
        self.assertEqual(result["reason"], "exact_title_but_author_conflict")

    def test_short_identical_abstract_cannot_corroborate(self):
        result = matcher.select_match(
            paper(authors=[], abstract="Short abstract."), [candidate(abstract="Short abstract.")]
        )
        self.assertEqual(result["status"], "manual_review")

    def test_fuzzy_titles_without_abstract_corroboration_never_autoaccept(self):
        result = matcher.select_match(paper(), [candidate(title="Learning Better Representation")])
        self.assertEqual(result["status"], "manual_review")
        self.assertEqual(result["reason"], "fuzzy_title_requires_review")

    def test_title_variant_requires_matching_authors_and_substantial_near_identical_abstract(self):
        result = matcher.select_match(
            paper(abstract=LONG_ABSTRACT),
            [candidate(title="Learning Better Representation", abstract=LONG_ABSTRACT)],
        )
        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["evidence"], "title_variant_authors_abstract")
        self.assertEqual(result["match_rules_version"], "1.3")
        self.assertEqual(matcher.MATCH_RULES_VERSION, "1.3")

    def test_title_variant_weak_or_short_abstract_stays_manual(self):
        for source_abstract, target_abstract in [
            ("Short identical abstract.", "Short identical abstract."),
            (LONG_ABSTRACT, LONG_ABSTRACT[:350]),
            (LONG_ABSTRACT, "An unrelated method with different results. " * 20),
        ]:
            result = matcher.select_match(
                paper(abstract=source_abstract),
                [candidate(title="Learning Better Representation", abstract=target_abstract)],
            )
            self.assertEqual(result["status"], "manual_review")

    def test_strong_abstract_cannot_override_unmatched_authors_for_title_variant(self):
        result = matcher.select_match(
            paper(abstract=LONG_ABSTRACT),
            [
                candidate(
                    title="Learning Better Representation",
                    authors=["Another Person"],
                    abstract=LONG_ABSTRACT,
                )
            ],
        )
        self.assertEqual(result["status"], "manual_review")
        self.assertIsNone(result["evidence"])

    def test_strong_abstract_cannot_override_unrelated_title(self):
        result = matcher.select_match(
            paper(abstract=LONG_ABSTRACT),
            [candidate(title="Attention Is All You Need", abstract=LONG_ABSTRACT)],
        )
        self.assertEqual(result["status"], "not_found")
        empty = matcher.select_match(
            paper(title="", abstract=LONG_ABSTRACT),
            [candidate(title="", abstract=LONG_ABSTRACT)],
        )
        self.assertEqual(empty["status"], "not_found")

    def test_low_coverage_author_subset_requires_strong_abstract_and_first_author(self):
        small = ["Alice Smith", "Bob Brown"]
        large = ["Alice Smith", "Carol Jones", "David Green", "Eva White", "Bob Brown"]
        for original_names, target_names in [(small, large), (large, small)]:
            result = matcher.select_match(
                paper(authors=original_names, abstract=LONG_ABSTRACT),
                [candidate(authors=target_names, abstract=LONG_ABSTRACT)],
            )
            self.assertEqual(result["status"], "matched")
            self.assertEqual(result["evidence"], "title_author_subset_abstract")
            self.assertTrue(result["assessments"][0]["author_comparison"]["revision_subset"])
        for target_names, abstract in [(large, ""), (large[1:] + large[:1], LONG_ABSTRACT)]:
            result = matcher.select_match(
                paper(authors=small, abstract=LONG_ABSTRACT),
                [candidate(authors=target_names, abstract=abstract)],
            )
            self.assertEqual(result["status"], "manual_review")

    def test_title_variant_with_verified_author_subset(self):
        result = matcher.select_match(
            paper(abstract=LONG_ABSTRACT),
            [
                candidate(
                    title="Learning Better Representation",
                    abstract=LONG_ABSTRACT,
                    authors=["Alice Smith", "Carol Jones", "Bob Brown"],
                )
            ],
        )
        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["evidence"], "title_author_subset_abstract")

    def test_low_coverage_subset_cannot_leave_named_author_unmatched(self):
        result = matcher.select_match(
            paper(authors=["Alice Smith", "Bob Brown", "Unmatched Author"], abstract=LONG_ABSTRACT),
            [
                candidate(
                    authors=["Alice Smith", "Carol Jones", "David Green", "Bob Brown"],
                    abstract=LONG_ABSTRACT,
                )
            ],
        )
        self.assertEqual(result["status"], "manual_review")
        self.assertFalse(result["assessments"][0]["author_comparison"]["revision_subset"])

    def test_low_coverage_subset_requires_two_full_unique_names(self):
        for original_names, target_names in [
            (["Alice Smith"], ["Alice Smith", "Bob Brown", "Carol Jones"]),
            (["A. Smith", "B. Brown"], ["Alice Smith", "Bob Brown", "Carol Jones"]),
            (["A. Smith", "Bob Brown"], ["Alice Smith", "Alan Smith", "Bob Brown"]),
        ]:
            result = matcher.select_match(
                paper(authors=original_names, abstract=LONG_ABSTRACT),
                [candidate(authors=target_names, abstract=LONG_ABSTRACT)],
            )
            self.assertEqual(result["status"], "manual_review")

    def test_multiple_corroborated_title_variants_remain_ambiguous(self):
        variants = [
            candidate(title="Learning Better Representation", abstract=LONG_ABSTRACT),
            candidate(
                arxiv_id="2402.02345v1",
                title="Learning Better Representations Today",
                abstract=LONG_ABSTRACT,
            ),
        ]
        result = matcher.select_match(paper(abstract=LONG_ABSTRACT), variants)
        self.assertEqual(result["status"], "manual_review")
        self.assertEqual(result["reason"], "multiple_corroborated_candidates")
        self.assertIsNone(result["evidence"])

    def test_exact_match_competing_with_corroborated_variant_is_ambiguous(self):
        result = matcher.select_match(
            paper(abstract=LONG_ABSTRACT),
            [
                candidate(abstract=LONG_ABSTRACT),
                candidate(
                    arxiv_id="2402.02345v1",
                    title="Learning Better Representation",
                    abstract=LONG_ABSTRACT,
                ),
            ],
        )
        self.assertEqual(result["status"], "manual_review")
        self.assertEqual(result["reason"], "multiple_corroborated_candidates")

    def test_reference_candidate_is_not_assumed_to_be_paper(self):
        result = matcher.select_match(paper(), [candidate(title="Attention Is All You Need")])
        self.assertEqual(result["status"], "not_found")

    def test_exact_title_ambiguity_requires_manual_review(self):
        result = matcher.select_match(paper(), [candidate(), candidate(arxiv_id="2402.02345v1")])
        self.assertEqual(result["status"], "manual_review")
        self.assertEqual(result["reason"], "multiple_distinct_exact_title_candidates")

    def test_duplicate_versions_are_one_candidate_using_latest(self):
        result = matcher.select_match(paper(), [candidate(arxiv_id="2401.01234v1"), candidate()])
        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["candidate"]["arxiv_id"], "2401.01234v2")
        self.assertEqual(len(result["assessments"]), 1)

    def test_nested_openreview_fields(self):
        nested = {
            "content": {
                "title": {"value": paper()["title"]},
                "authors": {"value": paper()["authors"]},
            }
        }
        self.assertEqual(matcher.select_match(nested, [candidate()])["status"], "matched")


class CoauthorConsensusTests(unittest.TestCase):
    def records(self):
        original_authors = ["Alice Smith", "Bob Brown", "Carol Jones", "David Green", "Mike Kirby"]
        arxiv_authors = original_authors[:-1] + ["Robert Kirby"]
        abstract = LONG_ABSTRACT + " " + LONG_ABSTRACT
        return (
            paper(authors=original_authors, abstract=abstract),
            candidate(authors=arxiv_authors, abstract=abstract),
        )

    def test_consensus_matches_work_and_preserves_unresolved_author_identity(self):
        original, metadata = self.records()
        result = matcher.select_match(original, [metadata])
        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["evidence"], "exact_title_abstract_coauthor_consensus")
        self.assertIn("work_identity_only_unresolved_author_names", result["reason"])
        self.assertEqual(result["assessments"][0]["author_status"], "conflict")
        self.assertEqual(result["candidate"]["authors"], metadata["authors"])
        self.assertEqual(original["authors"][-1], "Mike Kirby")
        self.assertEqual(metadata["authors"][-1], "Robert Kirby")
        authors = result["assessments"][0]["author_comparison"]
        self.assertEqual(authors["unmatched_paper_author_count"], 1)
        self.assertEqual(authors["unmatched_candidate_author_count"], 1)
        self.assertEqual(authors["full_name_matches"], 4)

    def test_identical_generic_but_short_abstract_is_insufficient(self):
        original, metadata = self.records()
        original["abstract"] = metadata["abstract"] = "We investigate models and report results."
        self.assertEqual(matcher.select_match(original, [metadata])["status"], "manual_review")

    def test_abstract_similarity_threshold_uses_unrounded_values(self):
        for changed_characters, status in [(2, "matched"), (5, "matched"), (6, "manual_review")]:
            with self.subTest(changed_characters=changed_characters):
                original, metadata = self.records()
                original["abstract"] = "x" * 1000
                metadata["abstract"] = "x" * (1000 - changed_characters) + "z" * changed_characters
                result = matcher.select_match(original, [metadata])
                self.assertEqual(result["status"], status)
                self.assertEqual(
                    result["assessments"][0]["abstract_similarity"], 1 - changed_characters / 1000
                )

    def test_both_abstracts_must_have_at_least_600_normalized_characters(self):
        for length, status in [(599, "manual_review"), (600, "matched")]:
            original, metadata = self.records()
            original["abstract"] = metadata["abstract"] = "x" * length
            self.assertEqual(matcher.select_match(original, [metadata])["status"], status)

    def test_two_unmatched_names_fail_even_with_80_percent_coverage(self):
        original, metadata = self.records()
        shared = [f"Author{index} Surname{index}" for index in range(8)]
        original["authors"] = shared + ["First Original", "Second Original"]
        metadata["authors"] = shared + ["First Different", "Second Different"]
        result = matcher.select_match(original, [metadata])
        self.assertEqual(result["status"], "manual_review")
        self.assertEqual(
            result["assessments"][0]["author_comparison"]["paper_author_coverage"], 0.8
        )

    def test_one_unmatched_name_requires_80_percent_coverage(self):
        original, metadata = self.records()
        original["authors"].pop(0)
        metadata["authors"].pop(0)
        self.assertEqual(matcher.select_match(original, [metadata])["status"], "manual_review")

    def test_coauthor_consensus_requires_full_names_and_complete_name_metadata(self):
        original, metadata = self.records()
        original["authors"] = ["A. Smith", "B. Brown", "C. Jones", "D. Green", "Mike Kirby"]
        metadata["authors"] = original["authors"][:-1] + ["Robert Kirby"]
        self.assertEqual(matcher.select_match(original, [metadata])["status"], "manual_review")
        original, metadata = self.records()
        original["authors"].append("Anonymous")
        metadata["authors"].append("Anonymous")
        self.assertEqual(matcher.select_match(original, [metadata])["status"], "manual_review")

    def test_title_variant_does_not_use_coauthor_consensus(self):
        original, metadata = self.records()
        metadata["title"] = "Learning Better Representation"
        self.assertEqual(matcher.select_match(original, [metadata])["status"], "manual_review")

    def test_competing_exact_title_prevents_work_consensus_acceptance(self):
        original, metadata = self.records()
        extra = {**metadata, "arxiv_id": "2402.02345v1"}
        result = matcher.select_match(original, [metadata, extra])
        self.assertEqual(result["status"], "manual_review")
        self.assertIsNone(result["evidence"])

    def test_unrelated_candidate_does_not_disable_unique_work_consensus(self):
        original, metadata = self.records()
        extra = {**metadata, "arxiv_id": "2402.02345v1", "title": "A Different Study"}
        result = matcher.select_match(original, [metadata, extra])
        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["evidence"], "exact_title_abstract_coauthor_consensus")


class RenamedWorkTests(unittest.TestCase):
    def records(self):
        abstract = LONG_ABSTRACT + " " + LONG_ABSTRACT
        return (
            paper(abstract=abstract),
            candidate(
                title="Geometric Latent Spaces Through Robust Reconstruction", abstract=abstract
            ),
        )

    def test_complete_authors_and_identical_abstract_support_substantially_changed_title(self):
        original, metadata = self.records()
        result = matcher.select_match(original, [metadata])
        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["evidence"], "author_abstract_identity")
        self.assertIn("changed_title", result["reason"])
        self.assertTrue(result["assessments"][0]["title_changed"])
        self.assertLess(result["assessments"][0]["title_similarity"], 0.85)
        self.assertEqual(result["candidate"]["title"], metadata["title"])
        self.assertEqual(original["title"], "Learning Better Representations")

    def test_substantially_changed_title_requires_strict_abstract_threshold(self):
        for changed_characters, expected in [
            (2, "matched"),
            (5, "matched"),
            (6, "not_found"),
            (142, "not_found"),
        ]:
            original, metadata = self.records()
            original["abstract"] = "x" * 1000
            metadata["abstract"] = "x" * (1000 - changed_characters) + "z" * changed_characters
            self.assertEqual(matcher.select_match(original, [metadata])["status"], expected)

    def test_generic_short_abstract_is_not_renamed_work_evidence(self):
        original, metadata = self.records()
        original["abstract"] = metadata["abstract"] = "We investigate models and report results."
        self.assertEqual(matcher.select_match(original, [metadata])["status"], "not_found")

    def test_author_subset_conflict_or_anonymous_names_do_not_identify_renamed_work(self):
        for names in [
            ["Alice Smith", "Bob Brown", "Carol Jones"],
            ["Alice Smith", "Another Person"],
            ["Anonymous"],
        ]:
            original, metadata = self.records()
            metadata["authors"] = names
            result = matcher.select_match(original, [metadata])
            self.assertEqual(result["status"], "not_found")
            self.assertIsNone(result["evidence"])

    def test_full_author_agreement_requires_at_least_two_full_name_matches(self):
        original, metadata = self.records()
        metadata["authors"] = ["A. Smith", "B. Brown"]
        result = matcher.select_match(original, [metadata])
        self.assertEqual(result["status"], "not_found")
        self.assertTrue(result["assessments"][0]["author_comparison"]["complete_author_match"])

    def test_multiple_corroborated_renamed_candidates_are_ambiguous(self):
        original, metadata = self.records()
        other = {**metadata, "arxiv_id": "2402.02345v1", "title": "A Further Renamed Study"}
        result = matcher.select_match(original, [metadata, other])
        self.assertEqual(result["status"], "manual_review")
        self.assertEqual(result["reason"], "multiple_corroborated_candidates")
        self.assertIsNone(result["evidence"])

    def test_unrelated_query_result_does_not_make_renamed_work_ambiguous(self):
        original, metadata = self.records()
        unrelated = candidate(
            arxiv_id="2402.02345v1",
            title="An Unrelated Study",
            authors=["Another Person"],
            abstract="Different topic and results.",
        )
        result = matcher.select_match(original, [metadata, unrelated])
        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["evidence"], "author_abstract_identity")


class AtomTests(unittest.TestCase):
    def test_metadata_and_version(self):
        payload = """<feed xmlns="http://www.w3.org/2005/Atom"
          xmlns:arxiv="http://arxiv.org/schemas/atom">
          <entry><id>http://arxiv.org/abs/2401.01234v2</id>
          <title>Learning\n Better Representations</title>
          <author><name>Alice Smith</name></author><author><name>Bob Brown</name></author>
          <summary>Multiline\n abstract.</summary><published>2024-01-03T00:00:00Z</published>
          <updated>2024-03-04T00:00:00Z</updated><arxiv:comment>ICLR 2024</arxiv:comment>
          <arxiv:doi>10.1000/example</arxiv:doi><category term="cs.LG"/>
          <link title="pdf" href="https://arxiv.org/pdf/2401.01234v2" type="application/pdf"/>
          </entry></feed>"""
        result = matcher.parse_atom_feed(payload)[0]
        self.assertEqual(result["arxiv_id"], "2401.01234v2")
        self.assertEqual(result["base_id"], "2401.01234")
        self.assertEqual(result["version"], 2)
        self.assertEqual(result["authors"], ["Alice Smith", "Bob Brown"])
        self.assertEqual(result["title"], paper()["title"])
        self.assertEqual(result["categories"], ["cs.LG"])

    def test_api_error_feed_is_not_an_empty_search(self):
        with self.assertRaisesRegex(matcher.ArxivMetadataError, "incorrect id format"):
            matcher.parse_atom_feed("""<feed xmlns="http://www.w3.org/2005/Atom"><entry>
              <id>http://arxiv.org/api/errors#incorrect_id</id><title>Error</title>
              <summary>incorrect id format</summary></entry></feed>""")

    def test_empty_feed_and_non_atom_response(self):
        self.assertEqual(matcher.parse_atom_feed('<feed xmlns="http://www.w3.org/2005/Atom"/>'), [])
        with self.assertRaises(matcher.ArxivMetadataError):
            matcher.parse_atom_feed("<html>Temporary outage</html>")


if __name__ == "__main__":
    unittest.main()
