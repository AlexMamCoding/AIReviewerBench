from urllib.parse import urlencode

import httpx
import pytest

from aireviewarena.adapters.reference_data import openreview
from aireviewarena.adapters.storage.filesystem import digest, read_json, write_json


def invitation():
    return {
        "id": "ICLR.cc/2025/Conference/-/Official_Review",
        "edit": {
            "note": {
                "content": {
                    "rating": {
                        "value": {
                            "param": {
                                "type": "string",
                                "enum": ["1: poor", "6: acceptable", "10: excellent"],
                            }
                        }
                    },
                    "summary": {"value": {"param": {"type": "string"}}},
                }
            }
        },
    }


def test_official_snapshot_archives_raw_form_and_ignores_review_quality_ratings(
    tmp_path, monkeypatch
):
    # All HTTP here is mocked; this test does not claim these fixture options are official facts.
    def handler(request):
        path = request.url.path
        if path == "/groups":
            return httpx.Response(200, json={"groups": [{"id": "ICLR.cc/2025/Conference"}]})
        if path == "/invitations":
            return httpx.Response(200, json={"invitations": [invitation()]})
        if path == "/notes":
            return httpx.Response(
                200,
                json={
                    "notes": [
                        {
                            "id": "review",
                            "invitations": [
                                "ICLR.cc/2025/Conference/Submission1/-/Official_Review"
                            ],
                            "content": {"rating": {"value": "6: acceptable"}},
                        },
                        {
                            "id": "quality",
                            "invitations": ["ICLR.cc/2025/Conference/Submission1/-/Rating"],
                            "content": {"rating": {"value": "10: excellent"}},
                        },
                    ]
                },
            )
        return httpx.Response(200, text="<html><body>Guidelines fixture</body></html>")

    original = httpx.Client
    monkeypatch.setattr(
        openreview.httpx,
        "Client",
        lambda **kw: original(transport=httpx.MockTransport(handler), **kw),
    )
    result = openreview.sync_reference("ICLR.cc/2025/Conference", tmp_path, ["forum"])
    rubric_path = tmp_path / "iclr2025_review_form.json"
    rubric = openreview.load_rubric(rubric_path, False)
    assert rubric["rating_allowed_values"] == ["1: poor", "6: acceptable", "10: excellent"]
    reference = read_json(tmp_path / "forums/forum/reference.json")
    assert reference["ratings"] == ["6"]
    assert reference["other_note_ids"] == ["quality"]
    assert result["official"] is True
    data = read_json(rubric_path)
    data["official_schema"]["properties"]["rating"]["enum"] = [1, 10]
    write_json(rubric_path, data)
    with pytest.raises(ValueError, match="differs"):
        openreview.load_rubric(rubric_path, False)


def test_reference_403_fails_closed(tmp_path, monkeypatch):
    original = httpx.Client
    monkeypatch.setattr(
        openreview.httpx,
        "Client",
        lambda **kw: original(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(403, json={"error": "forbidden"})
            ),
            **kw,
        ),
    )
    with pytest.raises(httpx.HTTPStatusError):
        openreview.sync_reference("ICLR.cc/2025/Conference", tmp_path)
    assert not (tmp_path / "iclr2025_review_form.json").exists()


def test_public_expired_submission_form_can_replace_inaccessible_super_form(tmp_path, monkeypatch):
    requests = []
    child = invitation()
    child["id"] = "ICLR.cc/2025/Conference/Submission17/-/Official_Review"

    def handler(request):
        requests.append(request)
        if request.url.path == "/groups":
            return httpx.Response(200, json={"groups": [{"id": "ICLR.cc/2025/Conference"}]})
        if request.url.path == "/invitations":
            identifier = request.url.params.get("id", "")
            if identifier == "ICLR.cc/2025/Conference/-/Official_Review":
                return httpx.Response(403, json={"error": "parent not public"})
            if request.url.params.get("replyForum") == "forum":
                return httpx.Response(
                    200,
                    json={
                        "invitations": [
                            {"id": "ICLR.cc/2025/Conference/Submission17/-/Public_Comment"}
                        ]
                    },
                )
            if identifier == child["id"] and request.url.params.get("expired") == "true":
                return httpx.Response(200, json={"invitations": [child]})
            return httpx.Response(403)
        if request.url.path == "/notes":
            return httpx.Response(200, json={"notes": []})
        return httpx.Response(200, text="<html>Official guidelines fixture</html>")

    original = httpx.Client
    monkeypatch.setattr(
        openreview.httpx,
        "Client",
        lambda **kw: original(transport=httpx.MockTransport(handler), **kw),
    )
    result = openreview.sync_reference("ICLR.cc/2025/Conference", tmp_path, ["forum"])
    snapshot = openreview.load_rubric(tmp_path / "iclr2025_review_form.json", False)
    assert result["official"] is True
    assert snapshot["source_invitation_id"] == child["id"]
    assert any(request.url.params.get("expired") == "true" for request in requests)


def archive_snapshot(tmp_path, source_id):
    raw_path = tmp_path / "official_invitation.raw.json"
    source = invitation()
    source["id"] = source_id
    write_json(raw_path, {"invitations": [source]})
    guide = tmp_path / "reviewer_guide.html"
    guide.write_text("Archived reviewer guidelines", encoding="utf-8")
    schema = openreview.extract_official_schema(source)
    snapshot = {
        "official": True,
        "verified": True,
        "venue": "ICLR.cc/2025/Conference",
        "source_url": openreview.API
        + "/invitations?"
        + urlencode({"id": source_id, "expired": "true"}),
        "source_invitation_id": source_id,
        "raw_file": raw_path.name,
        "source_sha256": digest(raw_path.read_bytes()),
        "guidelines_file": guide.name,
        "guidelines_sha256": digest(guide.read_bytes()),
        "official_schema": schema,
        "rating_allowed_values": schema["properties"]["rating"]["enum"],
    }
    path = tmp_path / "iclr2025_review_form.json"
    write_json(path, snapshot)
    return path


def test_child_official_snapshot_verifies_exact_archived_invitation_and_source(tmp_path):
    source_id = "ICLR.cc/2025/Conference/Submission3774/-/Official_Review"
    path = archive_snapshot(tmp_path, source_id)
    assert openreview.load_rubric(path, False)["source_invitation_id"] == source_id
    raw = tmp_path / "official_invitation.raw.json"
    raw.write_bytes(raw.read_bytes() + b" ")
    with pytest.raises(ValueError, match="raw hash mismatch"):
        openreview.load_rubric(path, False)


@pytest.mark.parametrize(
    "key,value",
    [
        ("source_invitation_id", "ICLR.cc/2025/Conference/Submission2557/-/Official_Review"),
        (
            "source_url",
            "https://api2.openreview.net/invitations?id=ICLR.cc/2025/Conference/-/Official_Review",
        ),
        (
            "source_url",
            "https://example.com/invitations?id=ICLR.cc/2025/Conference/Submission3774/-/Official_Review",
        ),
    ],
)
def test_child_snapshot_rejects_mismatched_source_identity(tmp_path, key, value):
    path = archive_snapshot(tmp_path, "ICLR.cc/2025/Conference/Submission3774/-/Official_Review")
    data = read_json(path)
    data[key] = value
    write_json(path, data)
    with pytest.raises(ValueError, match="URL/invitation ID mismatch"):
        openreview.load_rubric(path, False)


@pytest.mark.parametrize(
    "source_id",
    [
        "ICLR.cc/2024/Conference/Submission3774/-/Official_Review",
        "ICLR.cc/2025/Conference/Submission3774/-/Public_Comment",
        "ICLR.cc/2025/Conference/Submission3774/-/Rating",
    ],
)
def test_snapshot_requires_official_review_invitation_from_exact_venue(tmp_path, source_id):
    path = archive_snapshot(tmp_path, source_id)
    with pytest.raises(ValueError, match="Not an official paper review invitation"):
        openreview.load_rubric(path, False)


def test_openreview_credential_is_never_forwarded_to_guidelines(tmp_path, monkeypatch):
    dummy_token = "synthetic-openreview-token"
    monkeypatch.setenv("OPENREVIEW_TOKEN", dummy_token)
    observed = []

    def handler(request):
        observed.append((request.url.host, request.headers.get("Authorization")))
        if request.url.host == "iclr.cc":
            return httpx.Response(200, text="Official guideline fixture")
        if request.url.path == "/groups":
            return httpx.Response(200, json={"groups": [{"id": "ICLR.cc/2025/Conference"}]})
        return httpx.Response(200, json={"invitations": [invitation()]})

    original = httpx.Client
    monkeypatch.setattr(
        openreview.httpx,
        "Client",
        lambda **kw: original(transport=httpx.MockTransport(handler), **kw),
    )
    openreview.sync_reference("ICLR.cc/2025/Conference", tmp_path)
    assert observed[-1] == ("iclr.cc", None)
    assert all(
        auth == "Bearer " + dummy_token for host, auth in observed if host == "api2.openreview.net"
    )
    assert all(dummy_token not in p.read_text() for p in tmp_path.iterdir() if p.is_file())


@pytest.mark.parametrize(
    "changed,match",
    [
        ({"verified": False}, "verification incomplete"),
        ({"venue": "ICLR.cc/2024/Conference"}, "verification incomplete"),
        ({"guidelines_sha256": "mismatch"}, "Guidelines snapshot hash"),
        ({"rating_allowed_values": [1, 10]}, "summary disagrees"),
        (
            {
                "source_url": "http://api2.openreview.net/invitations?id=ICLR.cc/2025/Conference/Submission3774/-/Official_Review"
            },
            "URL/invitation",
        ),
        (
            {
                "source_url": "https://api2.openreview.net/notes?id=ICLR.cc/2025/Conference/Submission3774/-/Official_Review"
            },
            "URL/invitation",
        ),
    ],
)
def test_official_snapshot_rejects_incomplete_or_inconsistent_provenance(tmp_path, changed, match):
    path = archive_snapshot(tmp_path, "ICLR.cc/2025/Conference/Submission3774/-/Official_Review")
    write_json(path, {**read_json(path), **changed})
    with pytest.raises(ValueError, match=match):
        openreview.load_rubric(path, False)


def test_official_archive_requires_exactly_one_source_form(tmp_path):
    path = archive_snapshot(tmp_path, "ICLR.cc/2025/Conference/Submission3774/-/Official_Review")
    raw = tmp_path / "official_invitation.raw.json"
    write_json(raw, {"invitations": [invitation(), invitation()]})
    data = read_json(path)
    data["source_sha256"] = digest(raw.read_bytes())
    write_json(path, data)
    with pytest.raises(ValueError, match="exactly one"):
        openreview.load_rubric(path, False)


@pytest.mark.parametrize(
    "forms",
    [
        [],
        [
            {"id": "ICLR.cc/2025/Conference/Submission1/-/Public_Comment"},
            {"id": "ICLR.cc/2025/Conference/Submission2/-/Public_Comment"},
        ],
    ],
)
def test_ambiguous_forum_mapping_cannot_create_snapshot(tmp_path, monkeypatch, forms):
    def handler(request):
        if request.url.path == "/groups":
            return httpx.Response(200, json={"groups": []})
        if request.url.params.get("replyForum"):
            return httpx.Response(200, json={"invitations": forms})
        return httpx.Response(403)

    original = httpx.Client
    monkeypatch.setattr(
        openreview.httpx,
        "Client",
        lambda **kw: original(transport=httpx.MockTransport(handler), **kw),
    )
    with pytest.raises(ValueError, match="uniquely map"):
        openreview.sync_reference("ICLR.cc/2025/Conference", tmp_path, ["forum"])
    assert not (tmp_path / "iclr2025_review_form.json").exists()


@pytest.mark.parametrize("parent_status", [400, 403, 404])
def test_parent_http_failure_without_fallback_stays_failed(tmp_path, monkeypatch, parent_status):
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.path == "/groups":
            return httpx.Response(200, json={"groups": []})
        return httpx.Response(parent_status)

    original = httpx.Client
    monkeypatch.setattr(
        openreview.httpx,
        "Client",
        lambda **kw: original(transport=httpx.MockTransport(handler), **kw),
    )
    with pytest.raises(httpx.HTTPStatusError):
        openreview.sync_reference("ICLR.cc/2025/Conference", tmp_path)
    assert paths == ["/groups", "/invitations"]
    assert not (tmp_path / "iclr2025_review_form.json").exists()


def test_empty_parent_form_without_forum_cannot_authorize_snapshot(tmp_path, monkeypatch):
    def handler(request):
        return httpx.Response(200, json={"groups": [], "invitations": []})

    original = httpx.Client
    monkeypatch.setattr(
        openreview.httpx,
        "Client",
        lambda **kw: original(transport=httpx.MockTransport(handler), **kw),
    )
    with pytest.raises(ValueError, match="No public parent form"):
        openreview.sync_reference("ICLR.cc/2025/Conference", tmp_path)


@pytest.mark.parametrize("wrong_child_identity", [False, True])
def test_disagreeing_or_misidentified_child_forms_fail_closed(
    tmp_path, monkeypatch, wrong_child_identity
):
    def handler(request):
        if request.url.path == "/groups":
            return httpx.Response(200, json={"groups": []})
        identifier = request.url.params.get("id", "")
        if identifier == "ICLR.cc/2025/Conference/-/Official_Review":
            return httpx.Response(403)
        if forum := request.url.params.get("replyForum"):
            number = 1 if forum == "first" else 2
            return httpx.Response(
                200,
                json={
                    "invitations": [
                        {"id": f"ICLR.cc/2025/Conference/Submission{number}/-/Public_Comment"}
                    ]
                },
            )
        child = invitation()
        child["id"] = identifier if not wrong_child_identity else "wrong-child"
        if "/Submission2/" in identifier:
            child["edit"]["note"]["content"]["rating"]["value"]["param"]["enum"] = [1, 10]
        return httpx.Response(200, json={"invitations": [child]})

    original = httpx.Client
    monkeypatch.setattr(
        openreview.httpx,
        "Client",
        lambda **kw: original(transport=httpx.MockTransport(handler), **kw),
    )
    match = "public official submission form" if wrong_child_identity else "schemas disagree"
    with pytest.raises(ValueError, match=match):
        openreview.sync_reference("ICLR.cc/2025/Conference", tmp_path, ["first", "second"])
    assert not (tmp_path / "iclr2025_review_form.json").exists()


def test_fixture_rubric_cannot_authorize_formal_review_and_requires_a_scale(tmp_path):
    schema = {"type": "object", "properties": {"rating": {"type": "integer", "enum": [1, 10]}}}
    data = {"fixture": True, "official_schema": schema, "rating_allowed_values": [1, 10]}
    path = tmp_path / "fixture.json"
    write_json(path, data)
    with pytest.raises(ValueError, match="cannot authorize formal"):
        openreview.load_rubric(path, False)
    assert openreview.load_rubric(path, True)["fixture"] is True
    write_json(path, {**data, "fixture": False})
    with pytest.raises(ValueError, match="cannot authorize formal"):
        openreview.load_rubric(path, True)
    schema["properties"]["rating"]["enum"] = [1]
    write_json(path, {**data, "official_schema": schema, "rating_allowed_values": [1]})
    with pytest.raises(ValueError, match="at least two choices"):
        openreview.load_rubric(path, True)
