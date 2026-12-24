"""Shared HTTP request policy: robots.txt gating and minimum request spacing.

Both direct network paths (sitemap fetches in ``discover.py`` and
same-origin augmentation JSON GETs in ``generator.py``) go through one
``RequestGate`` so they honor the reviewed site spec's ``user_agent`` and
``crawl.min_delay_seconds`` and respect ``robots.txt``. Skillarum's crawler
keeps its own equivalent gate for BFS/resolve requests.
"""

from __future__ import annotations

import time
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx
from skillarum.urls import is_public_http_url, resolve_url

from .models import ResponseTooLargeError

_ROBOTS_MAX_BYTES = 64_000
_ROBOTS_REDIRECT_LIMIT = 5


def stream_get_bounded(
    client: httpx.Client,
    url: str,
    max_response_bytes: int,
    *,
    raise_for_status: bool = True,
) -> tuple[int, httpx.Headers, bytes]:
    """GET one URL without following redirects, streaming at most
    ``max_response_bytes`` bytes and rejecting an oversized declared
    ``Content-Length`` before reading the body."""
    with client.stream("GET", url, follow_redirects=False) as response:
        if raise_for_status and response.status_code >= 400:
            response.raise_for_status()
        declared = response.headers.get("content-length")
        if declared:
            try:
                declared_bytes = int(declared)
            except ValueError:
                declared_bytes = None
            if declared_bytes is not None and declared_bytes > max_response_bytes:
                raise ResponseTooLargeError(f"response exceeds byte limit: {url}")
        chunks: list[bytes] = []
        total = 0
        for chunk in response.iter_bytes():
            total += len(chunk)
            if total > max_response_bytes:
                raise ResponseTooLargeError(f"response exceeds byte limit: {url}")
            chunks.append(chunk)
        return response.status_code, response.headers, b"".join(chunks)


class RequestGate:
    """Per-run robots cache plus minimum inter-request delay."""

    def __init__(
        self,
        *,
        user_agent: str,
        min_delay_seconds: float = 0.0,
        timeout_seconds: float = 30.0,
        max_response_bytes: int = 3_000_000,
        allow_private_hosts: bool = False,
    ) -> None:
        self.user_agent = user_agent
        self.min_delay_seconds = min_delay_seconds
        self.timeout_seconds = timeout_seconds
        self.max_response_bytes = max_response_bytes
        self.allow_private_hosts = allow_private_hosts
        self._last_request: float | None = None
        self._robots: dict[str, RobotFileParser | None] = {}

    def _wait_for_slot(self) -> None:
        """Sleep until ``min_delay_seconds`` has elapsed since the previous
        request, then record the new request time."""
        if self._last_request is not None and self.min_delay_seconds > 0:
            remaining = self.min_delay_seconds - (time.monotonic() - self._last_request)
            if remaining > 0:
                time.sleep(remaining)
        self._last_request = time.monotonic()

    def _fetch_robots(self, robots_url: str) -> RobotFileParser | None:
        """Fetch and parse ``robots.txt``, following a bounded number of
        validated redirects; ``None`` means the file could not be trusted."""
        parser = RobotFileParser(robots_url)
        current_url = robots_url
        redirects = 0
        with httpx.Client(
            headers={"User-Agent": self.user_agent},
            timeout=self.timeout_seconds,
            follow_redirects=False,
            trust_env=False,
        ) as client:
            while True:
                self._wait_for_slot()
                try:
                    status_code, headers, body = stream_get_bounded(
                        client,
                        current_url,
                        min(_ROBOTS_MAX_BYTES, self.max_response_bytes),
                        raise_for_status=False,
                    )
                except (httpx.HTTPError, ResponseTooLargeError):
                    return None
                if status_code in {301, 302, 303, 307, 308}:
                    location = headers.get("location", "")
                    if not location:
                        return None
                    redirects += 1
                    if redirects > _ROBOTS_REDIRECT_LIMIT:
                        return None
                    try:
                        current_url = resolve_url(current_url, location)
                    except (TypeError, ValueError):
                        return None
                    if not is_public_http_url(
                        current_url,
                        allow_private=self.allow_private_hosts,
                        resolve_dns=True,
                    ):
                        return None
                    continue
                if status_code == 404:
                    parser.parse([])
                elif 200 <= status_code < 300:
                    parser.parse(body.decode("utf-8", errors="replace").splitlines())
                else:
                    return None
                return parser

    def _robots_parser(self, robots_url: str) -> RobotFileParser | None:
        if robots_url not in self._robots:
            self._robots[robots_url] = self._fetch_robots(robots_url)
        return self._robots[robots_url]

    def check_allowed(self, url: str) -> None:
        """Raise ``ValueError`` when ``robots.txt`` forbids ``url`` (or cannot
        be fetched), then wait for the next request slot."""
        parsed = urlparse(url)
        robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
        parser = self._robots_parser(robots_url)
        if parser is None:
            raise ValueError(f"robots.txt unavailable for {parsed.netloc}")
        if not parser.can_fetch(self.user_agent, url):
            raise ValueError(f"robots.txt disallows {url}")
        self._wait_for_slot()

    def prepare(self, url: str, *, respect_robots: bool = True) -> None:
        """Gate one outgoing request: enforce robots when requested and always
        wait for the minimum-delay slot."""
        if respect_robots:
            self.check_allowed(url)
        else:
            self._wait_for_slot()
