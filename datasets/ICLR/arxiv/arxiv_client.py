"""Serial, cached access to official arXiv metadata and versioned sources.

One client must be shared by metadata discovery and source downloads. The
caller owns the process-level output lock; the persisted request timestamp also
avoids a burst when a stopped collection resumes. No credentials are used.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
import threading
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import httpx

try:
    from .arxiv_match import ArxivMetadataError, normalize_arxiv_id, parse_atom_feed
except ImportError:  # Also support running the adjacent collector as a script.
    from arxiv_match import ArxivMetadataError, normalize_arxiv_id, parse_atom_feed


OFFICIAL_HOSTS = frozenset({"arxiv.org", "export.arxiv.org"})
API_URL = "https://export.arxiv.org/api/query"
MAX_SOURCE_BYTES = 512 * 1024 * 1024
MAX_API_BYTES = 32 * 1024 * 1024
MAX_OPERATION_SECONDS = 300.0
RETRY_STATUSES = frozenset({408, 429, 500, 502, 503, 504})


class ArxivClientError(RuntimeError):
    """A request, payload, cache, or time bound could not be satisfied."""


class ArxivHTTPError(ArxivClientError):
    def __init__(self, status_code: int, url: str):
        self.status_code = status_code
        self.url = url
        super().__init__(f"arXiv returned HTTP {status_code}: {url}")


class ArxivRateLimitError(ArxivClientError):
    """The required delay exceeds the bounded operation budget."""


class _Retryable(Exception):
    def __init__(self, error: Exception, delay: float):
        self.error = error
        self.delay = delay


def _utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _atomic_json(path: Path, data: dict[str, Any]) -> None:
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, sort_keys=True, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _official_url(value: str) -> httpx.URL:
    try:
        url = httpx.URL(value)
    except (httpx.InvalidURL, TypeError) as exc:
        raise ArxivClientError("Invalid arXiv request URL") from exc
    if (
        url.scheme != "https"
        or url.host not in OFFICIAL_HOSTS
        or url.port not in (None, 443)
        or url.username
        or url.password
    ):
        raise ArxivClientError(f"Refusing a URL outside official HTTPS arXiv hosts: {value}")
    return url


def _looks_like_html(prefix: bytes, content_type: str) -> bool:
    prefix = prefix.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    return "html" in content_type.lower() or prefix.startswith(
        (b"<!doctype html", b"<html", b"<head", b"<body")
    )


class ArxivClient:
    def __init__(
        self,
        cache_dir: Path,
        interval: float = 3.1,
        retries: int = 3,
        *,
        max_source_bytes: int = MAX_SOURCE_BYTES,
    ) -> None:
        if not math.isfinite(interval) or interval < 3:
            raise ValueError("arXiv requests require an interval of at least three seconds")
        if not isinstance(retries, int) or isinstance(retries, bool) or retries < 0:
            raise ValueError("retries must be a nonnegative integer")
        if max_source_bytes <= 0:
            raise ValueError("max_source_bytes must be positive")
        self.cache_dir = Path(cache_dir).resolve()
        self.interval = interval
        self.retries = retries
        self.max_source_bytes = max_source_bytes
        self._lock = threading.RLock()
        self._last_request = float("-inf")
        self._closed = False
        for directory in (self.cache_dir / "api", self.cache_dir / "sources"):
            directory.mkdir(parents=True, exist_ok=True)
        self._timestamp_path = self.cache_dir / "last_request.json"
        self._client = httpx.Client(
            headers={
                "User-Agent": "AIReviewArena-arxiv-collector/1.0",
                "Accept-Encoding": "identity",
            },
            limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
            timeout=httpx.Timeout(60.0, connect=30.0),
            follow_redirects=False,
        )

    def __enter__(self) -> ArxivClient:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def close(self) -> None:
        with self._lock:
            self._client.close()
            self._closed = True

    def _wait(self, delay: float, deadline: float) -> None:
        if delay <= 0:
            return
        if not math.isfinite(delay) or delay > MAX_OPERATION_SECONDS:
            raise ArxivRateLimitError("arXiv requires a wait longer than 300 seconds")
        if time.monotonic() + delay >= deadline:
            raise ArxivRateLimitError("Required arXiv wait exceeds the operation deadline")
        time.sleep(delay)

    def _before_request(self, deadline: float) -> None:
        if self._closed:
            raise ArxivClientError("arXiv client is closed")
        wall_delay = 0.0
        try:
            state = json.loads(self._timestamp_path.read_text(encoding="utf-8"))
            previous = float(state["requested_at_epoch"])
            if math.isfinite(previous):
                wall_delay = previous + self.interval - time.time()
        except (OSError, ValueError, TypeError, KeyError):
            pass
        monotonic_delay = self._last_request + self.interval - time.monotonic()
        self._wait(max(0.0, wall_delay, monotonic_delay), deadline)
        if time.monotonic() >= deadline:
            raise ArxivClientError("arXiv operation exceeded its 300-second deadline")
        # Record before sending so failures and restarts still respect the limit.
        _atomic_json(self._timestamp_path, {"requested_at_epoch": time.time()})
        self._last_request = time.monotonic()

    def _retry_delay(self, response: httpx.Response, attempt: int) -> float:
        value = response.headers.get("Retry-After")
        delay = min(60.0, self.interval * (2**attempt))
        if value is not None:
            try:
                parsed = float(value)
            except ValueError:
                try:
                    retry_at = parsedate_to_datetime(value)
                    if retry_at.tzinfo is None:
                        retry_at = retry_at.replace(tzinfo=UTC)
                    parsed = retry_at.timestamp() - time.time()
                except (ValueError, TypeError, OverflowError):
                    parsed = delay
            if not math.isfinite(parsed):
                raise ArxivRateLimitError("Invalid unbounded arXiv Retry-After value")
            delay = max(delay, parsed)
        if delay > MAX_OPERATION_SECONDS:
            raise ArxivRateLimitError("arXiv Retry-After exceeds the 300-second wait limit")
        return delay

    def _cached(self, path: Path, request_url: str, max_bytes: int) -> dict[str, Any] | None:
        try:
            metadata = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
            if (
                not isinstance(metadata, dict)
                or metadata.get("schema_version") != 1
                or metadata.get("request_url") != request_url
                or not isinstance(metadata.get("bytes"), int)
                or isinstance(metadata["bytes"], bool)
                or not 0 < metadata["bytes"] <= max_bytes
                or not re.fullmatch(r"[0-9a-f]{64}", str(metadata.get("sha256", "")))
                or not isinstance(metadata.get("retrieved_at"), str)
                or not isinstance(metadata.get("content_type"), str)
                or path.stat().st_size != metadata["bytes"]
            ):
                return None
            retrieved_at = datetime.fromisoformat(metadata["retrieved_at"].replace("Z", "+00:00"))
            if retrieved_at.tzinfo is None:
                return None
            _official_url(metadata["source_url"])
            digest = hashlib.sha256()
            with path.open("rb") as handle:
                prefix = handle.read(1024)
                digest.update(prefix)
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
            if digest.hexdigest() != metadata["sha256"] or _looks_like_html(
                prefix, metadata["content_type"]
            ):
                return None
            return metadata
        except (OSError, ValueError, TypeError, KeyError, ArxivClientError):
            return None

    def _fetch(
        self, request_url: str, path: Path, *, max_bytes: int, read_timeout: float
    ) -> tuple[Path, dict[str, Any]]:
        deadline = time.monotonic() + MAX_OPERATION_SECONDS
        for attempt in range(self.retries + 1):
            descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
            temporary = Path(temporary_name)
            try:
                with os.fdopen(descriptor, "wb") as output:
                    url = _official_url(request_url)
                    for redirect in range(6):
                        self._before_request(deadline)
                        remaining = deadline - time.monotonic()
                        timeout = httpx.Timeout(
                            min(read_timeout, remaining), connect=min(30.0, remaining)
                        )
                        with self._client.stream("GET", url, timeout=timeout) as response:
                            if response.status_code in {301, 302, 303, 307, 308}:
                                if redirect == 5 or "Location" not in response.headers:
                                    raise ArxivClientError(
                                        "arXiv redirect chain is invalid or too long"
                                    )
                                url = _official_url(str(url.join(response.headers["Location"])))
                                continue
                            if response.status_code in RETRY_STATUSES:
                                raise _Retryable(
                                    ArxivHTTPError(response.status_code, str(url)),
                                    self._retry_delay(response, attempt),
                                )
                            if response.status_code != 200:
                                raise ArxivHTTPError(response.status_code, str(url))
                            content_type = response.headers.get("Content-Type", "")
                            if _looks_like_html(b"", content_type):
                                raise ArxivClientError(
                                    "arXiv returned HTML instead of the requested data"
                                )
                            try:
                                content_length = int(response.headers.get("Content-Length", "0"))
                            except ValueError as exc:
                                raise ArxivClientError("Invalid arXiv Content-Length") from exc
                            if content_length < 0 or content_length > max_bytes:
                                raise ArxivClientError(
                                    "arXiv response exceeds the configured size limit"
                                )
                            size = 0
                            digest = hashlib.sha256()
                            prefix = bytearray()
                            # Preserve transport chunks: buffering up to a fixed chunk
                            # size could hide a slow trickle from the deadline check.
                            for chunk in response.iter_bytes():
                                if time.monotonic() >= deadline:
                                    raise ArxivClientError(
                                        "arXiv download exceeded its 300-second deadline"
                                    )
                                size += len(chunk)
                                if size > max_bytes:
                                    raise ArxivClientError(
                                        "arXiv response exceeds the configured size limit"
                                    )
                                if len(prefix) < 1024:
                                    prefix.extend(chunk[: 1024 - len(prefix)])
                                    if _looks_like_html(bytes(prefix), content_type):
                                        raise ArxivClientError(
                                            "arXiv returned HTML instead of source data"
                                        )
                                digest.update(chunk)
                                output.write(chunk)
                            if size == 0:
                                raise ArxivClientError("arXiv returned an empty response")
                            output.flush()
                            os.fsync(output.fileno())
                            metadata = {
                                "schema_version": 1,
                                "request_url": request_url,
                                "source_url": str(url),
                                "retrieved_at": _utc_now(),
                                "sha256": digest.hexdigest(),
                                "bytes": size,
                                "content_type": content_type,
                            }
                            return temporary, metadata
            except (_Retryable, httpx.TransportError) as exc:
                temporary.unlink(missing_ok=True)
                if attempt >= self.retries:
                    if isinstance(exc, _Retryable):
                        raise exc.error from exc
                    raise ArxivClientError(f"arXiv request failed after retries: {exc}") from exc
                delay = (
                    exc.delay
                    if isinstance(exc, _Retryable)
                    else min(60, self.interval * 2**attempt)
                )
                self._wait(delay, deadline)
            except BaseException:
                temporary.unlink(missing_ok=True)
                raise
        raise AssertionError("Unreachable arXiv retry state")

    def _commit(self, temporary: Path, path: Path, metadata: dict[str, Any]) -> None:
        os.replace(temporary, path)
        _atomic_json(path.with_suffix(".json"), metadata)

    def cached_metadata(self) -> list[dict[str, Any]]:
        """Return verified API feeds already on disk, making no HTTP requests.

        Invalid, incomplete, or non-API cache entries are ignored individually.
        The relative cache path and retrieval provenance identify the evidence
        for each parsed candidate without modifying cache state.
        """
        records = []
        with self._lock:
            for path in sorted((self.cache_dir / "api").glob("*.xml")):
                try:
                    companion = path.with_suffix(".json")
                    if path.is_symlink() or companion.is_symlink():
                        continue
                    hint = json.loads(companion.read_text(encoding="utf-8"))
                    if not isinstance(hint, dict) or not isinstance(hint.get("request_url"), str):
                        continue
                    request_url = hint["request_url"]
                    url = _official_url(request_url)
                    if url.path != "/api/query" or url.fragment:
                        continue
                    metadata = self._cached(path, request_url, MAX_API_BYTES)
                    if metadata is None:
                        continue
                    payload = path.read_bytes()
                    # The cache may be updated by another process between reads.
                    if (
                        len(payload) != metadata["bytes"]
                        or hashlib.sha256(payload).hexdigest() != metadata["sha256"]
                    ):
                        continue
                    candidates = parse_atom_feed(payload)
                except (OSError, ValueError, TypeError, KeyError, ArxivClientError):
                    continue
                records.append(
                    {
                        "cache_path": path.relative_to(self.cache_dir).as_posix(),
                        "sha256": metadata["sha256"],
                        "retrieved_at": metadata["retrieved_at"],
                        "request_url": request_url,
                        "candidates": candidates,
                    }
                )
        return records

    def query(self, search_query: str, start: int = 0, max_results: int = 100) -> bytes:
        if not isinstance(search_query, str) or not search_query.strip():
            raise ValueError("search_query must be nonempty")
        if not isinstance(start, int) or start < 0:
            raise ValueError("start must be a nonnegative integer")
        if not isinstance(max_results, int) or not 1 <= max_results <= 2000:
            raise ValueError("max_results must be between 1 and 2000")
        url = str(
            httpx.URL(
                API_URL,
                params={
                    "search_query": search_query,
                    "start": start,
                    "max_results": max_results,
                },
            )
        )
        key = hashlib.sha256(url.encode("utf-8")).hexdigest()
        path = self.cache_dir / "api" / f"{key}.xml"
        with self._lock:
            if self._cached(path, url, MAX_API_BYTES) is not None:
                payload = path.read_bytes()
                try:
                    parse_atom_feed(payload)
                except ArxivMetadataError:
                    pass
                else:
                    return payload
            temporary, metadata = self._fetch(url, path, max_bytes=MAX_API_BYTES, read_timeout=60)
            try:
                payload = temporary.read_bytes()
                parse_atom_feed(payload)
                self._commit(temporary, path, metadata)
                return payload
            finally:
                temporary.unlink(missing_ok=True)

    def download_source(self, versioned_id: str) -> dict[str, Any]:
        # Require a bare explicit identifier. URLs and inferred/latest versions
        # are deliberately rejected, even though the matcher can normalize URLs.
        normalized = normalize_arxiv_id(versioned_id)
        if (
            not isinstance(versioned_id, str)
            or not re.fullmatch(
                r"(?:\d{4}\.\d{4,5}|[A-Za-z][A-Za-z.-]*/\d{7})v[1-9]\d*", versioned_id
            )
            or normalized is None
        ):
            raise ValueError("A valid bare arXiv ID with an explicit version is required")
        url = f"https://export.arxiv.org/src/{normalized}"
        path = self.cache_dir / "sources" / f"{normalized.replace('/', '_')}.source"
        with self._lock:
            metadata = self._cached(path, url, self.max_source_bytes)
            cache_hit = metadata is not None
            if metadata is None:
                temporary, metadata = self._fetch(
                    url, path, max_bytes=self.max_source_bytes, read_timeout=120
                )
                try:
                    self._commit(temporary, path, metadata)
                finally:
                    temporary.unlink(missing_ok=True)
            return {
                "path": str(path),
                "sha256": metadata["sha256"],
                "bytes": metadata["bytes"],
                "source_url": metadata["source_url"],
                "retrieved_at": metadata["retrieved_at"],
                "cache_hit": cache_hit,
            }
