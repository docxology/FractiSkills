"""Request-policy gate tests: robots caching, redirects, and rate limits."""

from __future__ import annotations

import pytest
from pytest_httpserver import HTTPServer

from fractiskills.request_policy import RequestGate


def _base(server: HTTPServer) -> str:
    return f"http://127.0.0.1:{server.port}"


def test_robots_404_allows_requests() -> None:
    server = HTTPServer()
    server.start()
    server.expect_request("/robots.txt").respond_with_data("", status=404)
    try:
        gate = RequestGate(user_agent="Test/1.0", allow_private_hosts=True)
        gate.check_allowed(f"{_base(server)}/page")
    finally:
        server.stop()


def test_robots_server_error_fails_closed() -> None:
    server = HTTPServer()
    server.start()
    server.expect_request("/robots.txt").respond_with_data("error", status=500)
    try:
        gate = RequestGate(user_agent="Test/1.0", allow_private_hosts=True)
        with pytest.raises(ValueError, match="robots.txt unavailable"):
            gate.check_allowed(f"{_base(server)}/page")
    finally:
        server.stop()


def test_robots_redirect_is_followed() -> None:
    server = HTTPServer()
    server.start()
    base = _base(server)
    server.expect_request("/robots.txt").respond_with_data(
        "", status=301, headers={"Location": "/robots2.txt"}
    )
    server.expect_request("/robots2.txt").respond_with_data("User-agent: *\nAllow: /\n")
    try:
        gate = RequestGate(user_agent="Test/1.0", allow_private_hosts=True)
        gate.check_allowed(f"{base}/page")
    finally:
        server.stop()


def test_robots_redirect_without_location_fails_closed() -> None:
    server = HTTPServer()
    server.start()
    base = _base(server)
    server.expect_request("/robots.txt").respond_with_data("", status=301)
    try:
        gate = RequestGate(user_agent="Test/1.0", allow_private_hosts=True)
        with pytest.raises(ValueError, match="robots.txt unavailable"):
            gate.check_allowed(f"{base}/page")
    finally:
        server.stop()


def test_robots_redirect_to_private_host_fails_closed() -> None:
    server = HTTPServer()
    server.start()
    base = _base(server)
    server.expect_request("/robots.txt").respond_with_data(
        "", status=302, headers={"Location": f"{base}/robots2.txt"}
    )
    try:
        gate = RequestGate(user_agent="Test/1.0", allow_private_hosts=False)
        with pytest.raises(ValueError, match="robots.txt unavailable"):
            gate.check_allowed(f"{base}/page")
    finally:
        server.stop()


def test_robots_redirect_loop_fails_closed() -> None:
    server = HTTPServer()
    server.start()
    base = _base(server)
    server.expect_request("/robots.txt").respond_with_data(
        "", status=302, headers={"Location": "/robots.txt"}
    )
    try:
        gate = RequestGate(user_agent="Test/1.0", allow_private_hosts=True)
        with pytest.raises(ValueError, match="robots.txt unavailable"):
            gate.check_allowed(f"{base}/page")
    finally:
        server.stop()


def test_prepare_without_robots_enforces_delay(monkeypatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(
        "fractiskills.request_policy.time.sleep", lambda seconds: sleeps.append(seconds)
    )
    gate = RequestGate(user_agent="Test/1.0", min_delay_seconds=0.25)
    gate.prepare("https://x.example/a", respect_robots=False)
    gate.prepare("https://x.example/b", respect_robots=False)
    assert len(sleeps) == 1
    assert sleeps[0] >= 0.2
