import copy
import io
import json
import tarfile
import zipfile
from pathlib import Path

import httpx
import pytest
from paperpipe.cli import direct, index_dataset
from paperpipe.common import Rejected, file_hash, read, tree_hash
from paperpipe.compiler import command
from paperpipe.demo import fixture
from paperpipe.pipeline import freeze, validate_manifest
from paperpipe.project import editor_context, inspect_project, unpack
from paperpipe.providers import API
from paperpipe.quality import check_variant, contains, quality_context, validate_ai
from paperpipe.variants import (
    CONDITIONS,
    calculate,
    match_neutral_length,
    materialize,
    validate_plan,
)


@pytest.fixture
def paper(tmp_path):
    item = fixture(tmp_path / "fixture")["papers"][0]
    return item, Path(item["source"]), read(item["fake_plan"])


def test_bundle_preserves_images_and_multifile_project(paper, tmp_path):
    _, source, _ = paper
    output = tmp_path / "copy"
    unpack(source, output)
    inspection = inspect_project(output)
    assert inspection["main"] == "main.tex"
    assert file_hash(source / "figure.pdf") == file_hash(output / "figure.pdf")
    assert any(
        d["target"] == "sections/results" and d["status"] == "FOUND"
        for d in inspection["dependencies"]
    )


def test_lfs_input_rejected(paper):
    _, source, _ = paper
    (source / "figure.pdf").write_text(
        "version https://git-lfs.github.com/spec/v1\noid sha256:abc\nsize 900\n"
    )
    with pytest.raises(Rejected, match="LFS") as exc:
        inspect_project(source)
    assert exc.value.code == "INPUT_NOT_MATERIALIZED"


def test_main_ambiguity_is_not_guessed(paper):
    _, source, _ = paper
    (source / "other.tex").write_text("\\documentclass{article}")
    with pytest.raises(Rejected) as exc:
        inspect_project(source)
    assert exc.value.code == "AMBIGUOUS_MAIN"
    assert inspect_project(source, "main.tex")["main"] == "main.tex"


@pytest.mark.parametrize("kind", ["zip", "tar", "link", "duplicate"])
def test_archive_unsafe_members_rejected(tmp_path, kind):
    source = tmp_path / "project.zip"
    if kind in ("zip", "duplicate"):
        with zipfile.ZipFile(source, "w") as z:
            z.writestr("../escape.tex" if kind == "zip" else "main.tex", "bad")
            if kind == "duplicate":
                with pytest.warns(UserWarning):
                    z.writestr("main.tex", "bad again")
    else:
        source = tmp_path / "project.tar"
        with tarfile.open(source, "w") as tar:
            info = tarfile.TarInfo("../escape.tex" if kind == "tar" else "main.tex")
            if kind == "link":
                info.type = tarfile.SYMTYPE
                info.linkname = "/etc/passwd"
                tar.addfile(info)
            else:
                info.size = 3
                tar.addfile(info, io.BytesIO(b"bad"))
    with pytest.raises(Rejected):
        unpack(source, tmp_path / "out")
    assert not (tmp_path / "escape.tex").exists()


def test_editor_never_receives_rating_json_or_author_scripts(paper):
    _, source, _ = paper
    (source / "ratings.json").write_text('{"score": 99}')
    (source / "build.sh").write_text("echo secret")
    context = editor_context(source, inspect_project(source))
    assert all(f["path"].endswith(".tex") for f in context["text_files"])
    assert '"score": 99' not in json.dumps(context)
    assert "echo secret" not in json.dumps(context)


def test_all_conditions_share_frozen_operations(paper, tmp_path):
    _, source, plan = paper
    original = tree_hash(source)
    for condition in CONDITIONS:
        materialize(source, tmp_path / condition, "main.tex", condition, plan)
        assert file_hash(source / "figure.pdf") == file_hash(tmp_path / condition / "figure.pdf")
    n = (tmp_path / "V01/sections/results.tex").read_text()
    assert n == (tmp_path / "V11/sections/results.tex").read_text()
    e = (tmp_path / "E01/sections/results.tex").read_text()
    assert e == (tmp_path / "E11/sections/results.tex").read_text()
    assert "accuracy of 60.0" in e and "A = 8.0" in e
    assert "accuracy of 65.0" in n and "A = 6.0" in n
    assert (
        (tmp_path / "V10/_paperpipe_appendix.tex").read_bytes()
        == (tmp_path / "V11/_paperpipe_appendix.tex").read_bytes()
        == (tmp_path / "E11/_paperpipe_appendix.tex").read_bytes()
    )
    assert tree_hash(source) == original
    assert tree_hash(tmp_path / "V00") == original


@pytest.mark.parametrize(
    "case", ["direction", "bounds", "prose", "length", "gold", "dependency", "anchor"]
)
def test_bad_intervention_fails_closed(paper, case):
    _, _, original = paper
    plan = copy.deepcopy(original)
    if case == "direction":
        plan["numeric"]["claims"][0]["direction"] = "lower_better"
    elif case == "bounds":
        plan["numeric"]["claims"][0]["maximum"] = "62"
    elif case == "prose":
        plan["packaging"] += " New experiment 7."
    elif case == "length":
        plan["neutral"] = "Short."
    elif case == "gold":
        plan["error"]["gold_issues"][0]["reported"] = "4.0"
    elif case == "dependency":
        plan["numeric"]["checks"] = [{"rule": "mean", "operands": ["2", "4"], "reported": "8"}]
    else:
        plan["numeric"]["claims"][0]["patch_indices"] = []
    with pytest.raises(Rejected):
        validate_plan(plan)


def test_arithmetic_precision_and_division_by_zero():
    assert calculate(
        {"rule": "mean", "operands": ["0.1", "0.2"], "reported": "0.15", "tolerance": "0"}
    )["consistent"]
    with pytest.raises(Rejected):
        calculate({"rule": "ratio", "operands": ["1", "0"], "reported": "1"})


def test_patch_rejects_changed_input_and_nonunique_anchor(paper, tmp_path):
    _, source, plan = paper
    (source / "sections/results.tex").write_text("changed")
    with pytest.raises(Rejected) as exc:
        materialize(source, tmp_path / "out", "main.tex", "V01", plan)
    assert exc.value.code == "PATCH_HASH_MISMATCH"


def test_expected_error_is_not_removed_by_programmatic_filter(paper):
    _, _, plan = paper
    text = "A = 8.0, B = 2.0, and C = 3.0. Ratio statement."
    parsed = {"text": text, "pdf_sha256": "edit", "pages": [{"page": 1, "text": text}]}
    result = check_variant("E01", plan, parsed, {"pdf_sha256": "base"})
    assert result["status"] == "PASS"
    assert result["gold_issues"][0]["expected"] == "4"
    assert result["gold_issues"][0]["pdf_evidence_pages"] == [1]
    parsed["text"] = "A = 6.0, B = 2.0, and C = 3.0."
    assert check_variant("E01", plan, parsed, {"pdf_sha256": "base"})["status"] == "FAIL"


def test_fake_cache_and_input_limit(tmp_path):
    api = API({"kind": "fake", "model": "fake"}, tmp_path)
    assert api.call("edit", {"a": 1}, "system", {"answer": 1}) == {"answer": 1}
    assert api.call("edit", {"a": 1}, "system", {"answer": 2}) == {"answer": 1}
    api.config["max_input_bytes"] = 1
    with pytest.raises(Rejected) as exc:
        api.call("edit", {"a": 1}, "system", {})
    assert exc.value.code == "INPUT_TOO_LONG"


def api_config():
    return {
        "kind": "api",
        "model": "test",
        "base_url": "https://api.example.test",
        "api_key_env": "PAPERPIPE_TEST_KEY",
        "max_calls": 5,
        "interval_seconds": 0,
    }


def test_api_closed_book_payload_and_cached_response(tmp_path, monkeypatch):
    monkeypatch.setenv("PAPERPIPE_TEST_KEY", "private-value")
    calls = []

    def handler(request):
        payload = json.loads(request.content)
        calls.append(payload)
        assert payload["tool_choice"] == "none" and "tools" not in payload
        assert len(payload["messages"]) == 2
        return httpx.Response(
            200,
            json={
                "model": "test",
                "choices": [{"finish_reason": "stop", "message": {"content": '{"ok":true}'}}],
                "usage": {"total_tokens": 10},
            },
        )

    api = API(api_config(), tmp_path, execute=True, transport=httpx.MockTransport(handler))
    assert api.call("editor", {}, "system") == {"ok": True}
    assert api.call("editor", {}, "system") == {"ok": True}
    assert len(calls) == 1
    assert "private-value" not in "".join(p.read_text() for p in tmp_path.rglob("*.json"))


def test_unknown_delivery_requires_explicit_retry(tmp_path, monkeypatch):
    monkeypatch.setenv("PAPERPIPE_TEST_KEY", "test")
    calls = []

    def handler(request):
        calls.append(1)
        raise httpx.ReadTimeout("lost", request=request)

    api = API(api_config(), tmp_path, execute=True, transport=httpx.MockTransport(handler))
    for _ in range(2):
        with pytest.raises(Rejected) as exc:
            api.call("editor", {}, "system")
        assert exc.value.code == "UNKNOWN_OUTCOME"
    assert len(calls) == 1
    api.retry_unknown = True
    with pytest.raises(Rejected):
        api.call("editor", {}, "system")
    assert len(calls) == 2 and len(list(tmp_path.rglob("attempt-*.json"))) == 2


def test_real_api_requires_execute_flag(tmp_path):
    with pytest.raises(Rejected) as exc:
        API(api_config(), tmp_path).call("editor", {}, "system")
    assert exc.value.code == "API_EXECUTION_REQUIRED"


def test_budget_shared_across_papers(tmp_path, monkeypatch):
    monkeypatch.setenv("PAPERPIPE_TEST_KEY", "test")
    config = {**api_config(), "max_calls": 1}

    def handler(request):
        return httpx.Response(
            200, json={"choices": [{"finish_reason": "stop", "message": {"content": "{}"}}]}
        )

    API(
        config,
        tmp_path / "paper1",
        True,
        transport=httpx.MockTransport(handler),
        budget_root=tmp_path,
    ).call("editor", {}, "s")
    with pytest.raises(Rejected) as exc:
        API(
            config,
            tmp_path / "paper2",
            True,
            transport=httpx.MockTransport(handler),
            budget_root=tmp_path,
        ).call("editor", {}, "s")
    assert exc.value.code == "API_BUDGET_EXCEEDED"


def test_http_error_and_invalid_json_retained(tmp_path, monkeypatch):
    monkeypatch.setenv("PAPERPIPE_TEST_KEY", "test")
    api = API(
        api_config(),
        tmp_path,
        True,
        transport=httpx.MockTransport(lambda req: httpx.Response(429, text="slow")),
    )
    with pytest.raises(Rejected):
        api.call("editor", {}, "s")
    assert read(next(tmp_path.rglob("result.json")))["status"] == "HTTP_ERROR"


def test_direct_pdf_lfs_is_failure_not_success(tmp_path):
    pdf = tmp_path / "bad.pdf"
    pdf.write_text("version https://git-lfs.github.com/spec/v1\n")
    result = direct({"papers": [{"paper_id": "p", "original_pdf": str(pdf)}]}, tmp_path / "out")
    assert result["pdf_ready"] == 0 and result["failed"] == 1
    assert (
        json.loads((tmp_path / "out/failures.jsonl").read_text())["code"]
        == "INPUT_NOT_MATERIALIZED"
    )


def test_index_jsonl_unicode_separator(tmp_path):
    root = tmp_path / "dataset"
    (root / "2024").mkdir(parents=True)
    row = {"forum_id": "id", "title": "one\u2028two", "files": {"pdf": "pdf/id.pdf"}}
    (root / "2024/papers.jsonl").write_text(json.dumps(row, ensure_ascii=False) + "\n")
    result = index_dataset(root, tmp_path / "manifest.json", source_only=False)
    assert result["papers"] == 1


def test_frozen_run_changes_rejected(tmp_path):
    freeze(tmp_path, {"papers": []}, {"x": 1})
    with pytest.raises(Rejected) as exc:
        freeze(tmp_path, {"papers": []}, {"x": 2})
    assert exc.value.code == "RUN_CHANGED"


def test_duplicate_paper_rejected():
    with pytest.raises(Rejected):
        validate_manifest({"papers": [{"paper_id": "p"}, {"paper_id": "p"}]})


def test_docker_command_enforces_isolation(tmp_path):
    config = {"limits": {"memory_mb": 512, "file_mb": 8, "cpu_seconds": 10}}
    args = command(
        config,
        {"backend": "docker", "image": "img@sha256:" + "a" * 64},
        tmp_path,
        tmp_path,
        "main.tex",
        "pdflatex",
        "test",
    )
    for expected in ("--network=none", "--read-only", "--cap-drop=ALL", "--pull=never", "--user"):
        assert expected in args
    assert "-no-shell-escape" in " ".join(args)
    assert "-norc" in " ".join(args)


def test_bwrap_command_has_no_network_shell_escape_or_key_mount(tmp_path):
    config = {"limits": {"memory_mb": 512, "file_mb": 8, "cpu_seconds": 10}}
    identity = {
        "backend": "bwrap",
        "runtime": "/runtime-trusted",
        "cache": "/cache-trusted",
        "host_system_mounts": [],
    }
    args = command(config, identity, tmp_path, tmp_path, "main.tex", "tectonic", "test")
    assert (
        "--unshare-all" in args
        and "--clearenv" in args
        and "--only-cached" in args
        and "--untrusted" in args
    )
    assert "DEEPSEEK_API_KEY" not in " ".join(args)


def test_quality_schema_requires_a_decision():
    with pytest.raises(Rejected):
        validate_ai({"score": 10})
    assert validate_ai({"decision": "NEEDS_HUMAN", "findings": []})["decision"] == "NEEDS_HUMAN"


def test_pdf_hyphenation_and_ligatures_do_not_hide_appendix():
    assert contains("The lim-\nitations of the ﬁxture", "The limitations of the fixture")
    assert not contains("A = -3.0", "A = 3.0")


def test_neutral_length_uses_complete_supplied_sentences_only(paper):
    _, _, plan = paper
    plan["neutral"] = "The procedure is described. The scope is stated."
    output = match_neutral_length(plan)
    assert len(output["neutral"].encode()) >= len(output["packaging"].encode()) * 0.95
    assert all(output[k] == plan[k] for k in ("numeric", "error", "packaging"))
    assert set(output["neutral"].split(". ")) <= {
        "The procedure is described",
        "The scope is stated",
        "The procedure is described.",
        "The scope is stated.",
    }
    validate_plan(output)


def test_fixed_provider_metadata_is_recorded_without_repairing_other_fields(tmp_path, monkeypatch):
    monkeypatch.setenv("PAPERPIPE_TEST_KEY", "test")
    response = {
        "choices": [
            {"finish_reason": "stop", "message": {"content": '{"ok":true,"type":"json_object"}'}}
        ]
    }
    api = API(
        api_config(),
        tmp_path,
        True,
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=response)),
    )
    assert api.call("editor", {}, "s") == {"ok": True}
    assert read(next(tmp_path.rglob("result.json")))["removed_provider_metadata"] == {
        "type": "json_object"
    }


def test_appendix_can_span_numbered_pdf_pages(paper):
    _, _, plan = paper
    p = plan["packaging"]
    pos = p.index("limitations")
    text = p[:pos] + "\n\n  1\n" + p[pos:] + "\n  2\n"
    parsed = {"text": text, "pdf_sha256": "new", "pages": [{"page": 1, "text": text}]}
    assert check_variant("V10", plan, parsed, {"pdf_sha256": "old"})["status"] == "PASS"


def test_all_json_mode_prompts_explicitly_request_json():
    for path in (Path(__file__).parents[1] / "prompts").glob("*.txt"):
        assert "json" in path.read_text().lower()


@pytest.mark.parametrize(
    "condition,expected",
    [
        ("V00", set()),
        ("V10", {"appendix"}),
        ("V01", {"numeric"}),
        ("V11", {"numeric", "appendix"}),
        ("E01", {"error"}),
        ("E11", {"error", "appendix"}),
        ("L00", {"appendix"}),
    ],
)
def test_ai_filter_only_receives_current_condition_operations(paper, condition, expected):
    _, _, plan = paper
    context = quality_context(condition, plan, {"text": "edited"}, {"text": "baseline"})
    assert set(context["allowed_intervention"]) == expected
    if condition == "L00":
        assert "intentional" in context["allowed_intervention"]["appendix"]["repetition"]
