"""Offline contract tests for the collection client's network and file boundaries."""

from __future__ import annotations

import hashlib
import json
import traceback
from collections.abc import Callable
from pathlib import Path

import httpx
import pymupdf
import pytest

from datasets import iclr_openreview as api


@pytest.fixture
def mock_client(monkeypatch):
    actual_client = httpx.Client
    sleeps: list[float] = []
    monkeypatch.setattr(api.time, "sleep", sleeps.append)

    def make(handler: Callable, **kwargs):
        transport = httpx.MockTransport(handler)
        monkeypatch.setattr(
            api.httpx, "Client", lambda **options: actual_client(transport=transport, **options)
        )
        return api.OpenReviewClient(interval=0, **kwargs)

    make.sleeps = sleeps
    return make


@pytest.fixture
def pdf_bytes() -> bytes:
    with pymupdf.open() as document:
        document.new_page()
        return document.tobytes()


def test_login_keeps_only_token_and_discards_cookies(mock_client):
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path == "/login":
            assert json.loads(request.content) == {
                "id": "user@example.com",
                "password": "private-password",
                "expiresIn": 86400,
            }
            assert "authorization" not in request.headers
            return httpx.Response(
                200,
                json={"token": "private-token"},
                headers={"Set-Cookie": "secret=private-cookie"},
            )
        assert request.headers["authorization"] == "Bearer private-token"
        assert "cookie" not in request.headers
        return httpx.Response(200, json={"groups": []})

    with mock_client(handler, username="user@example.com", password="private-password") as client:
        assert client.token == "private-token"
        assert client.authenticated
        assert "private-password" not in repr(vars(client))
        assert "user@example.com" not in repr(vars(client))
        assert client.get_json("/groups", {"id": "ICLR.cc/2025/Conference"}) == {"groups": []}
    assert client.token is None
    assert not client.authenticated
    assert len(requests) == 2


@pytest.mark.parametrize("status", [401, 403])
def test_authentication_failures_are_not_retried_or_echoed(mock_client, status):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(status, json={"message": "private-token private-password"})

    with mock_client(handler, token="private-token", retries=4) as client:
        with pytest.raises(api.AuthenticationError) as error:
            client.get_json("/notes")
    rendered = "".join(traceback.format_exception(error.value))
    assert "private-token" not in rendered
    assert "private-password" not in rendered
    assert error.value.status_code == status
    assert len(calls) == 1
    assert mock_client.sleeps == []


def test_login_missing_token_does_not_echo_response(mock_client):
    with pytest.raises(api.AuthenticationError, match="login_token_missing") as error:
        mock_client(
            lambda request: httpx.Response(200, json={"password": "private-password"}),
            username="user",
            password="private-password",
        )
    assert "private-password" not in str(error.value)


def test_retry_after_and_transient_error_retry(mock_client):
    responses = iter(
        [
            httpx.Response(429, headers={"Retry-After": "7"}),
            httpx.Response(503),
            httpx.Response(200, json={"notes": []}),
        ]
    )
    with mock_client(lambda request: next(responses), retries=2) as client:
        assert client.get_json("/notes") == {"notes": []}
    assert mock_client.sleeps == [7.0, 2.0]


def test_retry_after_is_bounded():
    response = httpx.Response(429, headers={"Retry-After": "999999"})
    assert api.OpenReviewClient._retry_delay(response, 0) == api.MAX_RETRY_DELAY


def test_transport_retries_are_bounded_and_sanitized(mock_client):
    calls = []

    def handler(request):
        calls.append(request)
        raise httpx.ReadTimeout("private-token private-password", request=request)

    with mock_client(handler, retries=2) as client:
        with pytest.raises(api.OpenReviewError, match="transport_retries_exhausted") as error:
            client.get_json("/notes")
    assert len(calls) == 3
    assert mock_client.sleeps == [1.0, 2.0]
    rendered = "".join(traceback.format_exception(error.value))
    assert "ReadTimeout" not in rendered
    assert "private-token" not in rendered


@pytest.mark.parametrize("status", [400, 404, 418])
def test_other_client_errors_are_not_retried(mock_client, status):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(status, text="do not echo this body")

    with mock_client(handler) as client:
        with pytest.raises(api.OpenReviewError) as error:
            client.get_json("/notes")
    assert error.value.status_code == status
    assert "do not echo" not in str(error.value)
    assert len(calls) == 1


def test_redirect_is_not_followed(mock_client, tmp_path):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(302, headers={"Location": "https://untrusted.example/pdf"})

    with mock_client(handler, token="private-token") as client:
        with pytest.raises(api.OpenReviewError, match="redirect_refused"):
            client.download_pdf("https://openreview.net/pdf?id=paper", tmp_path / "paper.pdf")
    assert len(calls) == 1
    assert calls[0].url.host == "api2.openreview.net"
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "url",
    [
        "http://openreview.net/pdf?id=a",
        "https://openreview.net.evil.example/pdf?id=a",
        "https://api2.openreview.net@evil.example/pdf?id=a",
        "https://user:password@openreview.net/pdf?id=a",
        "https://openreview.net:8443/pdf?id=a",
        "https://openreview.net/forum?id=a",
        "https://api2.openreview.net/pdf?id=a#fragment",
        "//evil.example/pdf?id=a",
    ],
)
def test_untrusted_pdf_urls_never_make_requests(mock_client, tmp_path, url):
    def handler(request):
        pytest.fail("untrusted URL made a network request")

    with mock_client(handler, token="private-token") as client:
        with pytest.raises(api.OpenReviewError, match="untrusted_pdf_url"):
            client.download_pdf(url, tmp_path / "paper.pdf")
    assert list(tmp_path.iterdir()) == []


def test_throttle_enforces_minimum_request_interval(mock_client, monkeypatch):
    with mock_client(lambda request: httpx.Response(200, json={})) as client:
        client._interval = 0.35
        ticks = iter([10.0, 10.1, 10.35])
        monkeypatch.setattr(api.time, "monotonic", lambda: next(ticks))
        client.get_json("/groups")
        client.get_json("/groups")
    assert mock_client.sleeps == pytest.approx([0.25])


def test_cursor_pagination_preserves_filters_and_input(mock_client):
    requests = []
    responses = iter(
        [
            {"notes": [{"id": "a"}, {"id": "b"}], "count": 3},
            {"notes": [{"id": "c"}]},
        ]
    )

    def handler(request):
        requests.append(dict(request.url.params))
        return httpx.Response(200, json=next(responses))

    filters = {"invitation": "ICLR.cc/2025/Conference/-/Submission", "details": "directReplies"}
    with mock_client(handler) as client:
        assert list(client.iter_notes(filters, page_size=2)) == [
            {"id": "a"},
            {"id": "b"},
            {"id": "c"},
        ]
    assert "limit" not in filters
    assert requests[0] == {**filters, "sort": "id", "limit": "2", "count": "true"}
    assert requests[1] == {**filters, "sort": "id", "limit": "2", "count": "false", "after": "b"}


@pytest.mark.parametrize(
    "pages,code",
    [
        ([{"notes": [{"id": "a"}, {"id": "a"}], "count": 2}], "duplicate_note_id"),
        (
            [
                {"notes": [{"id": "a"}, {"id": "b"}], "count": 4},
                {"notes": [{"id": "b"}, {"id": "c"}]},
            ],
            "duplicate_note_id",
        ),
        ([{"notes": [{"id": "a"}], "count": 3}], "notes_count_mismatch"),
        ([{"notes": [{"id": "a"}, {"id": "b"}], "count": 1}], "notes_count_exceeded"),
        ([{"notes": [{"id": "a"}]}], "missing_or_invalid_notes_count"),
        ([{"notes": [{"title": "no id"}], "count": 1}], "invalid_note_id"),
        ([{"notes": {}, "count": 0}], "invalid_notes_page"),
        ([{"notes": [], "count": 1}], "notes_count_mismatch"),
        ([{"notes": [], "count": True}], "missing_or_invalid_notes_count"),
    ],
)
def test_inconsistent_pagination_fails_instead_of_silently_skipping(mock_client, pages, code):
    responses = iter(pages)
    with mock_client(lambda request: httpx.Response(200, json=next(responses))) as client:
        with pytest.raises(api.PaginationError, match=code):
            list(client.iter_notes({}, page_size=2))


def test_empty_note_collection(mock_client):
    with mock_client(lambda request: httpx.Response(200, json={"notes": [], "count": 0})) as client:
        assert list(client.iter_notes({})) == []


def test_full_final_page_is_followed_to_confirm_count(mock_client):
    responses = iter(
        [
            {"notes": [{"id": "a"}, {"id": "b"}], "count": 2},
            {"notes": [{"id": "c"}]},
        ]
    )
    with mock_client(lambda request: httpx.Response(200, json=next(responses))) as client:
        with pytest.raises(api.PaginationError, match="notes_count_exceeded"):
            list(client.iter_notes({}, page_size=2))


@pytest.mark.parametrize(
    "route",
    ["https://untrusted.example/notes", "//untrusted.example/notes", "/notes?token=private-token"],
)
def test_api_routes_cannot_override_host_or_include_credentials(mock_client, route):
    def handler(request):
        pytest.fail("invalid route made a network request")

    with mock_client(handler, token="private-token") as client:
        with pytest.raises(api.OpenReviewError, match="invalid_api_route"):
            client.get_json(route)


@pytest.mark.parametrize("payload", [b"not JSON private-token", b"[]"])
def test_invalid_json_response_is_sanitized(mock_client, payload):
    with mock_client(lambda request: httpx.Response(200, content=payload)) as client:
        with pytest.raises(api.OpenReviewError, match="invalid_json") as error:
            client.get_json("/notes")
    assert "private-token" not in str(error.value)


def test_pdf_validated_and_written_atomically(mock_client, pdf_bytes, tmp_path):
    target = tmp_path / "papers" / "paper.pdf"
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, content=pdf_bytes)

    with mock_client(handler, token="private-token") as client:
        metadata = client.download_pdf("/pdf?id=paper", target)
    assert target.read_bytes() == pdf_bytes
    assert metadata == {
        "sha256": hashlib.sha256(pdf_bytes).hexdigest(),
        "bytes": len(pdf_bytes),
        "page_count": 1,
    }
    assert requests[0].url == "https://api2.openreview.net/pdf?id=paper"
    assert requests[0].headers["authorization"] == "Bearer private-token"
    assert list(target.parent.iterdir()) == [target]


@pytest.mark.parametrize(
    "data,code",
    [
        (b"<html>access denied</html>", "invalid_pdf_magic"),
        (b"%PDF-1.7\ntruncated", "invalid_pdf_document"),
    ],
)
def test_invalid_pdf_preserves_existing_file(mock_client, tmp_path, data, code):
    target = tmp_path / "paper.pdf"
    target.write_bytes(b"existing-good-file")
    with mock_client(lambda request: httpx.Response(200, content=data)) as client:
        with pytest.raises(api.PDFValidationError, match=code):
            client.download_pdf("https://openreview.net/pdf?id=a", target)
    assert target.read_bytes() == b"existing-good-file"
    assert list(tmp_path.iterdir()) == [target]


def test_failed_atomic_replace_cleans_temp_and_preserves_file(
    mock_client, pdf_bytes, tmp_path, monkeypatch
):
    target = tmp_path / "paper.pdf"
    target.write_bytes(b"existing-good-file")

    def fail_replace(source: Path, destination: Path):
        assert source.parent == destination.parent
        raise OSError("private information")

    monkeypatch.setattr(api.os, "replace", fail_replace)
    with mock_client(lambda request: httpx.Response(200, content=pdf_bytes)) as client:
        with pytest.raises(api.OpenReviewError, match="pdf_storage_failed"):
            client.download_pdf("/pdf?id=a", target)
    assert target.read_bytes() == b"existing-good-file"
    assert list(tmp_path.iterdir()) == [target]
