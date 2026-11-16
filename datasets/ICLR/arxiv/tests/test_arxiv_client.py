"""Offline tests for the network and cache boundaries used by collection."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

MODULE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(MODULE_DIR))
try:
    SPEC = importlib.util.spec_from_file_location("arxiv_client", MODULE_DIR / "arxiv_client.py")
    assert SPEC is not None and SPEC.loader is not None
    client_module = importlib.util.module_from_spec(SPEC)
    SPEC.loader.exec_module(client_module)
finally:
    sys.path.remove(str(MODULE_DIR))

EMPTY_FEED = b'<feed xmlns="http://www.w3.org/2005/Atom"/>'
ERROR_FEED = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry>
<id>http://arxiv.org/api/errors#incorrect_id</id><title>Error</title>
<summary>incorrect id format</summary></entry></feed>"""
SOURCE = b"\x1f\x8b\x08\x00source-probe-payload"
PAPER_FEED = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry>
<id>http://arxiv.org/abs/2410.02392v2</id><title>Cached paper</title>
<author><name>Alice Example</name></author>
<summary>Evidence recovered without a network request.</summary></entry></feed>"""


class Chunks(httpx.SyncByteStream):
    def __init__(self, chunks, before_chunk=None):
        self.chunks = chunks
        self.before_chunk = before_chunk

    def __iter__(self):
        for chunk in self.chunks:
            if self.before_chunk:
                self.before_chunk()
            yield chunk


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.cache = Path(self.temporary.name)
        self.now = 0.0
        self.calls = []
        self.clients = []
        self.addCleanup(lambda: [client.close() for client in self.clients])
        self.addCleanup(patch.stopall)
        patch.object(client_module.time, "monotonic", lambda: self.now).start()
        patch.object(client_module.time, "time", lambda: 1_700_000_000 + self.now).start()
        patch.object(client_module.time, "sleep", self.advance).start()

    def advance(self, seconds):
        self.now += seconds

    def client(self, handler, **kwargs):
        client = client_module.ArxivClient(self.cache, **kwargs)
        client._client.close()

        def record(request):
            self.calls.append((self.now, request))
            return handler(request)

        client._client = httpx.Client(transport=httpx.MockTransport(record))
        self.clients.append(client)
        return client

    def assert_no_payloads(self):
        self.assertEqual(list((self.cache / "api").iterdir()), [])
        self.assertEqual(list((self.cache / "sources").iterdir()), [])

    def seed_api_cache(self, name, payload=EMPTY_FEED, **overrides):
        path = self.cache / "api" / f"{name}.xml"
        path.write_bytes(payload)
        metadata = {
            "schema_version": 1,
            "request_url": f"{client_module.API_URL}?search_query={name}",
            "source_url": f"{client_module.API_URL}?search_query={name}",
            "retrieved_at": "2026-11-16T00:00:00Z",
            "sha256": hashlib.sha256(payload).hexdigest(),
            "bytes": len(payload),
            "content_type": "application/atom+xml",
        }
        metadata.update(overrides)
        path.with_suffix(".json").write_text(json.dumps(metadata), encoding="utf-8")
        return path

    def test_cached_metadata_returns_sorted_verified_feeds_without_http(self):
        client = self.client(lambda _: self.fail("Offline cache recall must never request HTTP"))
        second = self.seed_api_cache("z", PAPER_FEED)
        first = self.seed_api_cache("a")
        before = {path: path.read_bytes() for path in (self.cache / "api").iterdir()}

        result = client.cached_metadata()

        self.assertEqual([record["cache_path"] for record in result], ["api/a.xml", "api/z.xml"])
        self.assertEqual(result[0]["candidates"], [])
        self.assertEqual(result[1]["candidates"][0]["arxiv_id"], "2410.02392v2")
        self.assertEqual(result[1]["candidates"][0]["title"], "Cached paper")
        for record, path in zip(result, [first, second], strict=True):
            metadata = json.loads(path.with_suffix(".json").read_text())
            for field in ("sha256", "retrieved_at", "request_url"):
                self.assertEqual(record[field], metadata[field])
        self.assertEqual(self.calls, [])
        self.assertFalse((self.cache / "last_request.json").exists())
        self.assertEqual(before, {path: path.read_bytes() for path in before})

    def test_cached_metadata_skips_corrupt_incomplete_and_malformed_entries(self):
        client = self.client(lambda _: self.fail("Invalid caches must not trigger HTTP repairs"))
        self.seed_api_cache("valid", PAPER_FEED)
        self.seed_api_cache("checksum", sha256="0" * 64)
        self.seed_api_cache("size", bytes=999)
        self.seed_api_cache("timestamp", retrieved_at="not a timestamp")
        self.seed_api_cache("missing").with_suffix(".json").unlink()
        self.seed_api_cache("bad_json").with_suffix(".json").write_text("not JSON")
        self.seed_api_cache("list_json").with_suffix(".json").write_text("[]")
        self.seed_api_cache("wrong_url_type", request_url=["https://export.arxiv.org/api/query"])
        for name, payload in (
            ("broken_xml", b"<feed"),
            ("wrong_xml", b"<outage/>"),
            ("api_error", ERROR_FEED),
            (
                "missing_id",
                b'<feed xmlns="http://www.w3.org/2005/Atom">'
                b"<entry><title>No identifier</title></entry></feed>",
            ),
        ):
            self.seed_api_cache(name, payload)

        result = client.cached_metadata()

        self.assertEqual([record["cache_path"] for record in result], ["api/valid.xml"])
        self.assertEqual(self.calls, [])

    def test_cached_metadata_rejects_untrusted_or_non_api_provenance(self):
        client = self.client(lambda _: self.fail("Untrusted cache must never trigger HTTP"))
        for index, url in enumerate(
            (
                "https://example.com/api/query?search_query=x",
                "http://export.arxiv.org/api/query?search_query=x",
                "https://arxiv.org/src/2410.02392v2",
                "https://export.arxiv.org/api/querying?search_query=x",
                "https://user@export.arxiv.org/api/query?search_query=x",
                "https://export.arxiv.org:444/api/query?search_query=x",
                "https://export.arxiv.org/api/query?search_query=x#fragment",
            )
        ):
            self.seed_api_cache(str(index), PAPER_FEED, request_url=url)
        self.seed_api_cache("source_untrusted", source_url="https://example.com/feed")
        target = self.seed_api_cache("symlink", PAPER_FEED)
        target.rename(target.with_suffix(".target"))
        target.symlink_to(target.with_suffix(".target"))

        self.assertEqual(client.cached_metadata(), [])
        self.assertEqual(self.calls, [])

    def test_query_caches_valid_atom_with_provenance_and_detects_corruption(self):
        client = self.client(lambda _: httpx.Response(200, content=EMPTY_FEED))
        self.assertEqual(client.query('ti:"test"'), EMPTY_FEED)
        self.assertEqual(client.query('ti:"test"'), EMPTY_FEED)
        self.assertEqual(len(self.calls), 1)
        path = next((self.cache / "api").glob("*.xml"))
        metadata = json.loads(path.with_suffix(".json").read_text())
        self.assertEqual(metadata["sha256"], hashlib.sha256(EMPTY_FEED).hexdigest())
        self.assertEqual(metadata["bytes"], len(EMPTY_FEED))
        self.assertIn("retrieved_at", metadata)
        self.assertEqual(self.calls[0][1].url.params["search_query"], 'ti:"test"')
        path.write_bytes(b"bad")
        self.assertEqual(client.query('ti:"test"'), EMPTY_FEED)
        self.assertEqual(len(self.calls), 2)
        self.assertGreaterEqual(self.calls[1][0] - self.calls[0][0], 3)

    def test_atom_api_error_and_non_atom_xml_are_not_cached(self):
        for payload in (ERROR_FEED, b"<outage/>"):
            with self.subTest(payload=payload):
                client = self.client(lambda _, body=payload: httpx.Response(200, content=body))
                with self.assertRaises(client_module.ArxivMetadataError):
                    client.query("test")
                self.assert_no_payloads()

    def test_malformed_cache_metadata_is_a_miss(self):
        client = self.client(lambda _: httpx.Response(200, content=SOURCE))
        first = client.download_source("2410.02392v2")
        Path(first["path"]).with_suffix(".json").write_text("[]")
        second = client.download_source("2410.02392v2")
        self.assertFalse(second["cache_hit"])
        self.assertEqual(len(self.calls), 2)

    def test_source_is_atomic_versioned_and_cached(self):
        client = self.client(lambda _: httpx.Response(200, content=SOURCE))
        first = client.download_source("2410.02392v2")
        self.assertFalse(first["cache_hit"])
        self.assertTrue(Path(first["path"]).is_absolute())
        self.assertEqual(Path(first["path"]).read_bytes(), SOURCE)
        self.assertEqual(first["sha256"], hashlib.sha256(SOURCE).hexdigest())
        self.assertEqual(first["source_url"], "https://export.arxiv.org/src/2410.02392v2")
        second = client.download_source("2410.02392v2")
        self.assertTrue(second["cache_hit"])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(list((self.cache / "sources").iterdir())), 2)

    def test_identifiers_require_a_bare_explicit_valid_version(self):
        client = self.client(lambda _: self.fail("Invalid IDs must not make HTTP requests"))
        for value in (
            "2410.02392",
            "2410.02392v0",
            "2413.02392v1",
            "../2410.02392v1",
            "https://arxiv.org/src/2410.02392v2",
            "2410.02392v2?secret=value",
            None,
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                client.download_source(value)

    def test_legacy_id_uses_safe_filename(self):
        client = self.client(lambda _: httpx.Response(200, content=SOURCE))
        result = client.download_source("hep-ex/0307015v1")
        self.assertEqual(Path(result["path"]).name, "hep-ex_0307015v1.source")
        self.assertTrue(result["source_url"].endswith("/hep-ex/0307015v1"))

    def test_redirects_are_rate_limited_and_only_allow_official_https_hosts(self):
        def handler(request):
            if request.url.host == "export.arxiv.org":
                return httpx.Response(
                    302, headers={"Location": "https://arxiv.org/src/2410.02392v2"}
                )
            return httpx.Response(200, content=SOURCE)

        client = self.client(handler)
        self.assertEqual(client.download_source("2410.02392v2")["bytes"], len(SOURCE))
        self.assertGreaterEqual(self.calls[1][0] - self.calls[0][0], 3)
        for target in (
            "https://example.com/source",
            "http://arxiv.org/source",
            "https://user@arxiv.org/source",
        ):
            with self.subTest(target=target):
                client = self.client(
                    lambda _, location=target: httpx.Response(302, headers={"Location": location})
                )
                with self.assertRaisesRegex(client_module.ArxivClientError, "official HTTPS"):
                    client.download_source("2410.02392v3")

    def test_retry_after_is_honored_and_http_status_survives_exhaustion(self):
        responses = iter(
            [
                httpx.Response(429, headers={"Retry-After": "12"}),
                httpx.Response(200, content=EMPTY_FEED),
            ]
        )
        client = self.client(lambda _: next(responses))
        client.query("test")
        self.assertGreaterEqual(self.calls[1][0] - self.calls[0][0], 12)
        client = self.client(lambda _: httpx.Response(503), retries=1)
        with self.assertRaises(client_module.ArxivHTTPError) as caught:
            client.query("other test")
        self.assertEqual(caught.exception.status_code, 503)
        self.assertEqual(len(self.calls), 4)

    def test_retry_after_longer_than_budget_fails_without_retry(self):
        client = self.client(lambda _: httpx.Response(429, headers={"Retry-After": "301"}))
        with self.assertRaises(client_module.ArxivRateLimitError):
            client.query("test")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.now, 0)
        self.assert_no_payloads()

    def test_transport_failure_retries_but_not_found_does_not(self):
        def handler(request):
            if len(self.calls) == 1:
                raise httpx.ConnectError("temporary failure", request=request)
            return httpx.Response(200, content=SOURCE)

        client = self.client(handler)
        client.download_source("2410.02392v2")
        self.assertEqual(len(self.calls), 2)
        client = self.client(lambda _: httpx.Response(404))
        with self.assertRaises(client_module.ArxivHTTPError) as caught:
            client.download_source("2410.02392v3")
        self.assertEqual(caught.exception.status_code, 404)
        self.assertEqual(len(self.calls), 3)

    def test_html_header_and_disguised_html_payload_are_rejected(self):
        for response in (
            httpx.Response(200, headers={"Content-Type": "text/html"}, content=b"error"),
            httpx.Response(
                200,
                headers={"Content-Type": "application/octet-stream"},
                content=b"  <!DOCTYPE html><html>outage",
            ),
        ):
            with self.subTest(response=response):
                client = self.client(lambda _, item=response: item)
                with self.assertRaisesRegex(client_module.ArxivClientError, "HTML"):
                    client.download_source("2410.02392v2")
                self.assert_no_payloads()

    def test_declared_and_streamed_size_limits_remove_partial_files(self):
        for response in (
            httpx.Response(200, content=SOURCE),
            httpx.Response(200, stream=Chunks([SOURCE[:5], SOURCE[5:]])),
        ):
            with self.subTest(response=response):
                client = self.client(lambda _, item=response: item, max_source_bytes=10)
                with self.assertRaisesRegex(client_module.ArxivClientError, "size limit"):
                    client.download_source("2410.02392v2")
                self.assert_no_payloads()

    def test_slow_stream_deadline_removes_partial_file(self):
        response = httpx.Response(
            200, stream=Chunks([b"a" * 65536, b"b" * 65536], lambda: self.advance(160))
        )
        client = self.client(lambda _: response)
        with self.assertRaisesRegex(client_module.ArxivClientError, "deadline"):
            client.download_source("2410.02392v2")
        self.assert_no_payloads()

    def test_rate_timestamp_survives_client_restart(self):
        first = self.client(lambda _: httpx.Response(200, content=EMPTY_FEED))
        first.query("first")
        first.close()
        second = self.client(lambda _: httpx.Response(200, content=EMPTY_FEED))
        second.query("second")
        self.assertGreaterEqual(self.calls[1][0] - self.calls[0][0], 3)

    def test_interval_cannot_disable_official_rate_limit(self):
        for value in (0, 2.99, float("nan"), float("inf")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                client_module.ArxivClient(self.cache, interval=value)


if __name__ == "__main__":
    unittest.main()
