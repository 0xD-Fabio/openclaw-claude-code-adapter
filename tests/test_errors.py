"""Tests for structured error handling."""

import json

from adapter.errors import error_response, format_process_error


def test_error_response_basic():
    resp = error_response(500, "Something broke", "server_error")
    assert resp.status_code == 500
    body = json.loads(resp.body)
    assert body["error"]["message"] == "Something broke"
    assert body["error"]["type"] == "server_error"
    assert body["error"]["code"] is None


def test_error_response_with_metadata():
    resp = error_response(
        502,
        "Connection failed",
        "service_unavailable",
        request_id="req-123",
        agent_id="agent-abc",
    )
    assert resp.status_code == 502
    body = json.loads(resp.body)
    assert body["error"]["agent_id"] == "agent-abc"
    # Check header
    assert resp.headers.get("X-Request-Id") == "req-123"


def test_format_process_error_with_stderr():
    class FakeError(Exception):
        def __init__(self):
            self.stderr = "Error: file not found\nTraceback..."
            self.exit_code = 1

    msg = format_process_error(FakeError())
    assert "exit_code=1" in msg
    assert "Error: file not found" in msg


def test_format_process_error_truncation():
    class FakeError(Exception):
        def __init__(self):
            self.stderr = "x" * 600
            self.exit_code = None

    msg = format_process_error(FakeError())
    # Should be truncated with ...
    assert msg.endswith("...")
    assert len(msg) < 700
