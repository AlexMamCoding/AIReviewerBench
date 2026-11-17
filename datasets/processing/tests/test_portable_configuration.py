import pytest
from paperpipe.common import Rejected, write
from paperpipe.configuration import PROCESSING_ROOT, REPO_ROOT, load_config


def test_portable_roots_are_computed_and_nested_values_expand(tmp_path, monkeypatch):
    monkeypatch.setenv("REPO_ROOT", "/untrusted/env/value")
    monkeypatch.setenv("TECTONIC_RUNTIME", "/opt/trusted-tex")
    config = tmp_path / "config.json"
    write(config, {"root": "${REPO_ROOT}", "items": ["${TECTONIC_RUNTIME}", 2, False]})
    assert load_config(config) == {"root": str(REPO_ROOT), "items": ["/opt/trusted-tex", 2, False]}
    assert (REPO_ROOT / "pyproject.toml").is_file()


def test_unset_placeholder_has_actionable_error(tmp_path, monkeypatch):
    monkeypatch.delenv("PAPERPIPE_MISSING_TEST_VAR", raising=False)
    config = tmp_path / "config.json"
    write(config, {"value": "${PAPERPIPE_MISSING_TEST_VAR}"})
    with pytest.raises(Rejected) as error:
        load_config(config)
    assert error.value.code == "CONFIG_ENV_MISSING"
    assert "PAPERPIPE_MISSING_TEST_VAR" in str(error.value)


def test_fake_config_needs_no_api_or_optional_parser(monkeypatch):
    monkeypatch.setenv("TECTONIC_RUNTIME", "/opt/tex")
    monkeypatch.delenv("TECTONIC_CACHE", raising=False)
    monkeypatch.delenv("AI_SCIENTIST_ROOT", raising=False)
    config = load_config(PROCESSING_ROOT / "configs/local.bwrap.fake.json")
    assert config["compiler"]["cache"] == str(PROCESSING_ROOT / ".runtime-cache/tectonic")
    assert config["pdf"]["parser"] == "pymupdf"


def test_literal_absolute_paths_remain_supported(tmp_path):
    path = tmp_path / "config.json"
    write(path, {"runtime": "/opt/tex", "limit": 4, "unused": None})
    assert load_config(path) == {"runtime": "/opt/tex", "limit": 4, "unused": None}
