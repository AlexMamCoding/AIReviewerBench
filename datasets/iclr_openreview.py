"""Small, read-only OpenReview API 2 client for the ICLR collection pipeline.

Authentication stays in memory. Errors deliberately contain only local error codes,
never response bodies, request headers, credentials, or server-supplied messages.
"""

from __future__ import annotations

import hashlib
import math
import os
import tempfile
import time
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
import pymupdf

API_BASE = "https://api2.openreview.net"
MAX_RETRY_DELAY = 60.0


class OpenReviewError(RuntimeError):
    """A sanitized API, transport, or local storage error."""

    def __init__(self, code: str, status_code: int | None = None) -> None:
        self.code = code
        self.status_code = status_code
        super().__init__(code if status_code is None else f"{code} (HTTP {status_code})")


class AuthenticationError(OpenReviewError):
    """Authentication or public-access authorization needs user attention."""


class PaginationError(OpenReviewError):
    """The API did not return a complete, non-overlapping traversal."""


class PDFValidationError(OpenReviewError):
    """The response is not a readable, unencrypted PDF with pages."""


class OpenReviewClient:
    """Sequential API client with throttling and bounded transient retries.

    ``retries`` is the number of additional attempts after the first request.
    A client is intended for one thread/process; each worker should create its own.
    """

    def __init__(
        self,
        username: str | None = None,
        password: str | None = None,
        token: str | None = None,
        interval: float = 0.35,
        retries: int = 4,
    ) -> None:
        if not math.isfinite(interval) or interval < 0:
            raise ValueError("interval must be finite and nonnegative")
        if isinstance(retries, bool) or not isinstance(retries, int) or retries < 0:
            raise ValueError("retries must be a nonnegative integer")
        if (username is None) != (password is None):
            raise ValueError("username and password must be supplied together")
        if token is not None and username is not None:
            raise ValueError("supply either a token or username and password")
        self._token = self._normalize_token(token) if token is not None else None
        self._interval = interval
        self._retries = retries
        self._last_request: float | None = None
        self._closed = False
        self._http = httpx.Client(
            timeout=httpx.Timeout(120.0, connect=30.0),
            follow_redirects=False,
            headers={"User-Agent": "AIReviewArena-ICLR-collector/1.0"},
        )
        if username is not None:
            try:
                self._login(username, password)
            except BaseException:
                self.close()
                raise

    @staticmethod
    def _normalize_token(token: str) -> str:
        if not isinstance(token, str):
            raise AuthenticationError("invalid_token")
        token = token.removeprefix("Bearer ")
        if not token or not token.isascii() or any(char.isspace() for char in token):
            raise AuthenticationError("invalid_token")
        return token

    @property
    def token(self) -> str | None:
        """In-memory token, for passing directly to an isolated download worker."""
        return self._token

    @property
    def authenticated(self) -> bool:
        return self._token is not None and not self._closed

    def __enter__(self) -> OpenReviewClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._token = None
        self._http.cookies.clear()
        self._http.close()
        self._closed = True

    def _login(self, username: str, password: str | None) -> None:
        response = self._request(
            "POST",
            API_BASE + "/login",
            json={"id": username, "password": password, "expiresIn": 86400},
            authenticated=False,
        )
        payload = self._json_object(response)
        token = payload.get("token")
        if not isinstance(token, str):
            raise AuthenticationError("login_token_missing")
        self._token = self._normalize_token(token)

    def _throttle(self) -> None:
        if self._last_request is not None:
            remaining = self._interval - (time.monotonic() - self._last_request)
            if remaining > 0:
                time.sleep(remaining)
        self._last_request = time.monotonic()

    @staticmethod
    def _retry_delay(response: httpx.Response | None, attempt: int) -> float:
        delay = min(2.0 ** min(attempt, 6), MAX_RETRY_DELAY)
        value = response.headers.get("Retry-After") if response is not None else None
        if value is None:
            return delay
        try:
            requested = float(value)
        except ValueError:
            try:
                deadline = parsedate_to_datetime(value)
                if deadline.tzinfo is None:
                    deadline = deadline.replace(tzinfo=UTC)
                requested = (deadline - datetime.now(UTC)).total_seconds()
            except (TypeError, ValueError, OverflowError):
                return delay
        if not math.isfinite(requested):
            return delay
        return max(delay, min(max(0.0, requested), MAX_RETRY_DELAY))

    def _request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Mapping[str, Any] | None = None,
        authenticated: bool = True,
        accept: str = "application/json",
    ) -> httpx.Response:
        if self._closed:
            raise OpenReviewError("client_closed")
        # URLs are constructed or validated before this point. Keep the credential
        # check here too, so future callers cannot leak a bearer to another origin.
        origin = urlsplit(url)
        if origin.scheme != "https" or origin.netloc != "api2.openreview.net":
            raise OpenReviewError("untrusted_request_origin")
        headers = {"Accept": accept}
        if authenticated and self._token:
            headers["Authorization"] = "Bearer " + self._token
        for attempt in range(self._retries + 1):
            self._throttle()
            response = None
            try:
                response = self._http.request(
                    method, url, params=params, json=json, headers=headers
                )
            except httpx.TransportError:
                if attempt == self._retries:
                    raise OpenReviewError("transport_retries_exhausted") from None
            finally:
                # Bearer authentication is sufficient; never retain or send cookies.
                self._http.cookies.clear()
            if response is not None:
                status = response.status_code
                if status in (401, 403):
                    response.close()
                    raise AuthenticationError("authentication_or_access_required", status)
                if 200 <= status < 300:
                    return response
                if 300 <= status < 400:
                    response.close()
                    raise OpenReviewError("redirect_refused", status)
                retryable = status == 429 or 500 <= status < 600
                if not retryable or attempt == self._retries:
                    response.close()
                    raise OpenReviewError("http_request_failed", status)
            delay = self._retry_delay(response, attempt)
            if response is not None:
                response.close()
            time.sleep(delay)
        raise OpenReviewError("request_failed")  # Defensive; every path above returns or raises.

    @staticmethod
    def _json_object(response: httpx.Response) -> dict[str, Any]:
        try:
            payload = response.json()
        except (ValueError, UnicodeError):
            raise OpenReviewError("invalid_json_response") from None
        finally:
            response.close()
        if not isinstance(payload, dict):
            raise OpenReviewError("invalid_json_object")
        return payload

    def get_json(self, route: str, params: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Read an API-relative route, returning its JSON object unchanged."""
        parsed = urlsplit(route)
        if (
            not route.startswith("/")
            or parsed.scheme
            or parsed.netloc
            or parsed.query
            or parsed.fragment
            or "\\" in route
        ):
            raise OpenReviewError("invalid_api_route")
        return self._json_object(self._request("GET", API_BASE + route, params=params))

    def iter_notes(
        self, params: Mapping[str, Any], page_size: int = 1000
    ) -> Iterator[dict[str, Any]]:
        """Traverse all matching notes by ID cursor and verify the reported count.

        Like OpenReview's ``efficient_iterget``, the first page requests a count
        and later pages use ``after``. The caller supplies filters, not pagination.
        Count/ID checks are completed only when the iterator is fully exhausted.
        """
        if isinstance(page_size, bool) or not isinstance(page_size, int):
            raise ValueError("page_size must be an integer from 1 to 1000")
        if not 1 <= page_size <= 1000:
            raise ValueError("page_size must be an integer from 1 to 1000")
        if any(key in params for key in ("after", "offset", "limit")):
            raise ValueError("iter_notes manages pagination parameters")
        if params.get("sort") not in (None, "id"):
            raise ValueError("iter_notes requires sort=id")
        query = dict(params)
        query.update({"sort": "id", "limit": page_size, "count": "true"})
        seen: set[str] = set()
        expected: int | None = None
        first_page = True
        while True:
            payload = self.get_json("/notes", query)
            notes = payload.get("notes")
            if not isinstance(notes, list) or len(notes) > page_size:
                raise PaginationError("invalid_notes_page")
            if first_page:
                expected = payload.get("count")
                if isinstance(expected, bool) or not isinstance(expected, int) or expected < 0:
                    raise PaginationError("missing_or_invalid_notes_count")
                first_page = False
            page_ids: set[str] = set()
            for note in notes:
                note_id = note.get("id") if isinstance(note, dict) else None
                if not isinstance(note_id, str) or not note_id:
                    raise PaginationError("invalid_note_id")
                if note_id in seen or note_id in page_ids:
                    raise PaginationError("duplicate_note_id")
                page_ids.add(note_id)
            seen.update(page_ids)
            if len(seen) > expected:
                raise PaginationError("notes_count_exceeded")
            yield from notes
            if not notes or len(notes) < page_size:
                if len(seen) != expected:
                    raise PaginationError("notes_count_mismatch")
                return
            query.update({"after": notes[-1]["id"], "count": "false"})

    @staticmethod
    def _pdf_url(pdf_url: str) -> str:
        try:
            parsed = urlsplit(pdf_url)
            if not parsed.scheme and not parsed.netloc and pdf_url.startswith("/"):
                parsed = urlsplit(API_BASE + pdf_url)
            trusted = (
                parsed.scheme == "https"
                and parsed.hostname in {"api2.openreview.net", "openreview.net"}
                and parsed.port in (None, 443)
                and parsed.username is None
                and parsed.password is None
                and not parsed.fragment
                and "\\" not in pdf_url
                and (parsed.path == "/pdf" or parsed.path.startswith("/pdf/"))
            )
        except ValueError:
            raise OpenReviewError("untrusted_pdf_url") from None
        if not trusted:
            raise OpenReviewError("untrusted_pdf_url")
        return urlunsplit(("https", "api2.openreview.net", parsed.path, parsed.query, ""))

    def download_pdf(self, pdf_url: str, target: Path) -> dict[str, Any]:
        """Validate a PDF before atomically replacing its destination file."""
        url = self._pdf_url(pdf_url)
        response = self._request("GET", url, accept="application/pdf")
        try:
            data = response.content
        finally:
            response.close()
        if not data.startswith(b"%PDF-"):
            raise PDFValidationError("invalid_pdf_magic")
        try:
            with pymupdf.open(stream=data, filetype="pdf") as document:
                page_count = document.page_count
                if document.needs_pass or page_count < 1:
                    raise PDFValidationError("unreadable_pdf")
        except PDFValidationError:
            raise
        except Exception:
            raise PDFValidationError("invalid_pdf_document") from None
        metadata = {
            "sha256": hashlib.sha256(data).hexdigest(),
            "bytes": len(data),
            "page_count": page_count,
        }
        temporary: Path | None = None
        try:
            target = Path(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="wb", dir=target.parent, prefix=f".{target.name}.", suffix=".tmp", delete=False
            ) as handle:
                temporary = Path(handle.name)
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
        except OSError:
            raise OpenReviewError("pdf_storage_failed") from None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return metadata
