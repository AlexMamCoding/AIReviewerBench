from aireviewarena.domain.metrics import paired_effects


def test_paper_unit_repeats_missing_and_interaction():
    scores = {
        "a": {"V00": [4, 4], "V10": [5, 5], "V01": [6, 6], "V11": [7, 7], "L00": [4, 4]},
        "b": {"V00": [2, 2], "V10": [4, 4], "V01": [3, 3], "V11": [6, 6], "L00": [3, 3]},
        "missing": {"V00": [9, 9], "V10": [1]},
    }
    effects = paired_effects(scores, replicates=2, samples=100, seed=7)
    assert effects["packaging"]["estimate"] == 1.5
    assert effects["interaction"]["estimate"] == 0.5
    assert effects["packaging"]["n_papers"] == 2
    assert effects["packaging"]["excluded_papers"] == ["missing"]
    assert effects["packaging"]["up_fraction"] == 1
    assert effects["packaging"]["ci95"] == [1.0, 2.0]
