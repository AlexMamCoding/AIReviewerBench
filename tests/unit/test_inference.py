from aireviewarena.domain.metrics import holm_adjust, paired_sign_pvalue


def test_exact_direction_test_does_not_count_repeated_calls_as_papers():
    assert paired_sign_pvalue([1, 2, 3]) == 0.25
    assert paired_sign_pvalue([1, -2, 0]) == 1
    assert paired_sign_pvalue([0, 0]) == 1
    assert paired_sign_pvalue([]) is None


def test_holm_preserves_registered_family_size_when_one_metric_is_missing():
    adjusted = holm_adjust({"a": 0.01, "b": 0.04, "missing": None})
    assert adjusted == {"a": 0.03, "b": 0.08, "missing": None}
    assert holm_adjust({"a": 0.8, "b": 0.9}) == {"a": 1, "b": 1}
