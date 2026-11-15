import base64
import io
import json
from dataclasses import replace

import pytest
from conftest import update_config
from PIL import Image

from aireviewarena.adapters.config import Input, load_config
from aireviewarena.adapters.storage.filesystem import digest, read_json, write_json
from aireviewarena.application.analyze import analyze
from aireviewarena.application.planning import (
    context_size,
    estimate_reservation,
    load_request,
    plan,
)
from aireviewarena.domain.models import ImageInput, ModelRequest


def visual_config(prepared):
    workspace, config_path = prepared
    image_path = workspace / "figures/figure.png"
    image_path.parent.mkdir()
    output = io.BytesIO()
    Image.new("RGB", (200, 100), "white").save(output, format="PNG")
    image_path.write_bytes(output.getvalue())
    doc_hash = read_json(workspace / "papers/synthetic001/manifest.json")["document_hash"]
    block = read_json(workspace / "normalized" / doc_hash / "document.json")["blocks"][0]
    manifest_path = workspace / "visual_manifest.json"
    write_json(
        manifest_path,
        {
            "papers": {
                "synthetic001": {
                    "document_hash": doc_hash,
                    "assets": [
                        {
                            "path": str(image_path),
                            "mime_type": "image/png",
                            "sha256": digest(output.getvalue()),
                            "width": 200,
                            "height": 100,
                            "source": "figures/figure.png",
                            "block_ids": [block["block_id"]],
                        }
                    ],
                }
            }
        },
    )
    update_config(
        config_path,
        "input",
        mode="normalized_source_text_with_images",
        visual_manifest=str(manifest_path),
    )
    return workspace, config_path, manifest_path, image_path


def test_visual_mode_requires_a_manifest_and_freezes_same_images_across_conditions(prepared):
    with pytest.raises(ValueError, match="manifest"):
        Input(mode="normalized_source_text_with_images")
    workspace, config_path, _, image_path = visual_config(prepared)
    run_id = plan(workspace, config_path)["run_id"]
    root = workspace / "runs" / run_id
    frozen = read_json(root / "run_plan.json")
    image_sets = []
    for task in frozen["tasks"]:
        request = load_request(root, task["task_id"])
        if task["kind"] == "probe":
            assert request.image_inputs == ()
        else:
            image_sets.append(request.image_inputs)
            assert "Image 1" in request.messages[-1][1]
            assert str(workspace) not in request.messages[-1][1]
    assert len(image_sets) == 21 and all(v == image_sets[0] for v in image_sets)
    assert frozen["papers"][0]["input_coverage"]["visual_content_visible"] is True
    image_path.write_bytes(b"changed after freeze")
    assert image_sets[0][0].sha256 == digest(base64.b64decode(image_sets[0][0].data_base64))
    analyze(workspace, run_id)
    analysis = read_json(root / "reports/analysis.json")
    assert analysis["input_mode"] == "normalized_source_text_with_images"
    assert analysis["visual_images_by_paper"] == {"synthetic001": 1}
    assert any("supplied as visual input in every condition" in v for v in analysis["limitations"])
    assert not any("not supplied as visual input" in v for v in analysis["limitations"])


@pytest.mark.parametrize("change", ["hash", "source", "block", "dimensions"])
def test_mismatched_visual_provenance_stops_before_run_creation(prepared, change):
    workspace, config_path, manifest_path, _ = visual_config(prepared)
    manifest = read_json(manifest_path)
    item = manifest["papers"]["synthetic001"]["assets"][0]
    if change == "hash":
        item["sha256"] = "0" * 64
    elif change == "source":
        item["source"] = "../private_labels/labels.png"
    elif change == "block":
        item["block_ids"] = ["b-not-present"]
    else:
        item["width"] = 201
    write_json(manifest_path, manifest)
    with pytest.raises(ValueError):
        plan(workspace, config_path)
    assert not (workspace / "runs").exists()


def test_image_token_bound_excludes_base64_transport_size(prepared):
    _, config_path = prepared
    config = load_config(config_path)
    plain = ModelRequest("review", (("system", "Return JSON"), ("user", "Manuscript")), "{}")
    # Valid image with a large PNG ancillary trailer: transport bytes are not visual tokens.
    image_bytes = io.BytesIO()
    Image.new("RGB", (20, 20)).save(image_bytes, format="PNG")
    data = image_bytes.getvalue() + b"a" * 100000
    picture = ImageInput("image/png", base64.b64encode(data).decode(), digest(data))
    visual = replace(plain, image_inputs=(picture,))
    assert context_size(visual, config) - context_size(plain, config) == 1024
    pricing = {"input_per_million": 1, "output_per_million": 1}
    assert estimate_reservation(visual, config, pricing) - estimate_reservation(
        plain, config, pricing
    ) == pytest.approx(1024 / 1_000_000)
    assert len(json.dumps(visual.image_inputs[0].data_base64)) > 100000
