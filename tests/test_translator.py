"""Tests for SSE translation with mock StreamEvents."""

import asyncio
import json

import pytest

from adapter.models import UsageInfo
from adapter.translator import (
    _extract_text_delta,
    _extract_tool_input_delta,
    _extract_tool_use_start,
    _extract_usage,
    _is_content_block_stop,
    _is_message_stop,
    collect_full_response,
    format_sse_done,
    format_sse_line,
    timed_stream,
    translate_stream,
)


def test_format_sse_line():
    data = {"key": "value"}
    line = format_sse_line(data)
    assert line.startswith("data: ")
    assert line.endswith("\n\n")
    parsed = json.loads(line.removeprefix("data: ").strip())
    assert parsed["key"] == "value"


def test_format_sse_done():
    assert format_sse_done() == "data: [DONE]\n\n"


def test_extract_text_delta_with_text():
    event = {
        "type": "content_block_delta",
        "delta": {"type": "text_delta", "text": "Hello"},
    }
    assert _extract_text_delta(event) == "Hello"


def test_extract_text_delta_non_text():
    assert _extract_text_delta({"type": "content_block_start"}) is None


def test_extract_text_delta_json_delta():
    event = {
        "type": "content_block_delta",
        "delta": {"type": "input_json_delta", "partial_json": "{}"},
    }
    assert _extract_text_delta(event) is None


def test_is_message_stop():
    assert _is_message_stop({"type": "message_stop"}) is True
    assert _is_message_stop({"type": "content_block_delta"}) is False


def test_extract_usage_from_message_delta():
    result = _extract_usage({
        "type": "message_delta",
        "usage": {"input_tokens": 100, "output_tokens": 50},
    })
    assert result is not None
    assert result["input_tokens"] == 100
    assert result["output_tokens"] == 50


def test_extract_usage_from_non_delta():
    assert _extract_usage({"type": "content_block_delta"}) is None


def test_usage_info_defaults():
    usage = UsageInfo()
    assert usage.prompt_tokens == 0
    assert usage.completion_tokens == 0
    assert usage.total_tokens == 0


# --- Tool call extraction tests ---


def test_extract_tool_use_start():
    event = {
        "type": "content_block_start",
        "content_block": {"type": "tool_use", "id": "toolu_123", "name": "Bash"},
    }
    result = _extract_tool_use_start(event)
    assert result == ("toolu_123", "Bash")


def test_extract_tool_use_start_text_block():
    """content_block_start with type=text should return None."""
    event = {
        "type": "content_block_start",
        "content_block": {"type": "text", "text": ""},
    }
    assert _extract_tool_use_start(event) is None


def test_extract_tool_input_delta():
    event = {
        "type": "content_block_delta",
        "delta": {"type": "input_json_delta", "partial_json": '{"cmd":'},
    }
    assert _extract_tool_input_delta(event) == '{"cmd":'


def test_extract_tool_input_delta_text_type():
    """text_delta should not be picked up as tool input."""
    event = {
        "type": "content_block_delta",
        "delta": {"type": "text_delta", "text": "hello"},
    }
    assert _extract_tool_input_delta(event) is None


def test_is_content_block_stop():
    assert _is_content_block_stop({"type": "content_block_stop"}) is True
    assert _is_content_block_stop({"type": "content_block_delta"}) is False


# --- Mock helpers for stream tests ---


class MockStreamEvent:
    """Mimics claude_agent_sdk.types.StreamEvent for testing."""

    def __init__(self, event: dict):
        self.event = event


class MockResultMessage:
    """Mimics claude_agent_sdk.types.ResultMessage for testing."""

    def __init__(self, session_id="sess-1", usage=None, total_cost_usd=0.0):
        self.session_id = session_id
        self.usage = usage
        self.total_cost_usd = total_cost_usd


async def _async_iter(items):
    """Helper to create an async iterator from a list."""
    for item in items:
        yield item


# Monkey-patch isinstance checks for our mocks
import adapter.translator as _translator_mod

_orig_isinstance = builtins_isinstance = isinstance


def _patched_isinstance_for_tests(obj, cls):
    """Allow MockStreamEvent/MockResultMessage to pass isinstance checks."""
    from claude_agent_sdk.types import ResultMessage, StreamEvent

    if cls is StreamEvent and type(obj).__name__ == "MockStreamEvent":
        return True
    if cls is ResultMessage and type(obj).__name__ == "MockResultMessage":
        return True
    return _orig_isinstance(obj, cls)


# --- Stream translation integration tests ---


@pytest.mark.asyncio
async def test_translate_stream_with_tool_calls(monkeypatch):
    """Full tool call stream: start → input deltas → stop → result."""
    monkeypatch.setattr("builtins.isinstance", _patched_isinstance_for_tests)

    events = [
        # Text first
        MockStreamEvent(
            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "I'll run that."}}
        ),
        # Tool use start
        MockStreamEvent(
            {
                "type": "content_block_start",
                "content_block": {"type": "tool_use", "id": "toolu_abc", "name": "Bash"},
            }
        ),
        # Tool input deltas
        MockStreamEvent(
            {"type": "content_block_delta", "delta": {"type": "input_json_delta", "partial_json": '{"comma'}}
        ),
        MockStreamEvent(
            {"type": "content_block_delta", "delta": {"type": "input_json_delta", "partial_json": 'nd":"ls"}'}}
        ),
        # Content block stop
        MockStreamEvent({"type": "content_block_stop"}),
        # Result
        MockResultMessage(usage={"input_tokens": 10, "output_tokens": 5}),
    ]

    chunks = []
    async for line in translate_stream(_async_iter(events), "req-1", "model-1"):
        if line.startswith("data: ") and not line.strip().endswith("[DONE]"):
            chunks.append(json.loads(line.removeprefix("data: ").strip()))

    # First chunk: role
    assert chunks[0]["choices"][0]["delta"]["role"] == "assistant"
    # Second: text content
    assert chunks[1]["choices"][0]["delta"]["content"] == "I'll run that."
    # Third: tool call start with function name
    tc_start = chunks[2]["choices"][0]["delta"]["tool_calls"][0]
    assert tc_start["id"] == "toolu_abc"
    assert tc_start["function"]["name"] == "Bash"
    # Fourth + Fifth: argument deltas
    tc_arg1 = chunks[3]["choices"][0]["delta"]["tool_calls"][0]
    assert tc_arg1["function"]["arguments"] == '{"comma'
    tc_arg2 = chunks[4]["choices"][0]["delta"]["tool_calls"][0]
    assert tc_arg2["function"]["arguments"] == 'nd":"ls"}'
    # Last: stop chunk with finish_reason=tool_calls
    assert chunks[-1]["choices"][0]["finish_reason"] == "tool_calls"


@pytest.mark.asyncio
async def test_translate_stream_text_only_finish_reason(monkeypatch):
    """Text-only stream should have finish_reason=stop."""
    monkeypatch.setattr("builtins.isinstance", _patched_isinstance_for_tests)

    events = [
        MockStreamEvent(
            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Hello"}}
        ),
        MockResultMessage(),
    ]

    chunks = []
    async for line in translate_stream(_async_iter(events), "req-1", "model-1"):
        if line.startswith("data: ") and not line.strip().endswith("[DONE]"):
            chunks.append(json.loads(line.removeprefix("data: ").strip()))

    assert chunks[-1]["choices"][0]["finish_reason"] == "stop"


@pytest.mark.asyncio
async def test_collect_full_response_with_tool_calls(monkeypatch):
    """collect_full_response should return tool_calls list."""
    monkeypatch.setattr("builtins.isinstance", _patched_isinstance_for_tests)

    events = [
        MockStreamEvent(
            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Running..."}}
        ),
        MockStreamEvent(
            {
                "type": "content_block_start",
                "content_block": {"type": "tool_use", "id": "toolu_xyz", "name": "Read"},
            }
        ),
        MockStreamEvent(
            {"type": "content_block_delta", "delta": {"type": "input_json_delta", "partial_json": '{"path":"/tmp"}'}}
        ),
        MockStreamEvent({"type": "content_block_stop"}),
        MockResultMessage(usage={"input_tokens": 20, "output_tokens": 10}),
    ]

    text, usage, tool_calls, result_msg = await collect_full_response(_async_iter(events))

    assert text == "Running..."
    assert len(tool_calls) == 1
    assert tool_calls[0]["id"] == "toolu_xyz"
    assert tool_calls[0]["function"]["name"] == "Read"
    assert tool_calls[0]["function"]["arguments"] == '{"path":"/tmp"}'
    assert usage.prompt_tokens == 20


@pytest.mark.asyncio
async def test_collect_full_response_no_tools(monkeypatch):
    """collect_full_response with no tools should return empty list."""
    monkeypatch.setattr("builtins.isinstance", _patched_isinstance_for_tests)

    events = [
        MockStreamEvent(
            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Hi"}}
        ),
        MockResultMessage(),
    ]

    text, usage, tool_calls, result_msg = await collect_full_response(_async_iter(events))

    assert text == "Hi"
    assert tool_calls == []


# --- Timeout tests ---


async def _slow_iter():
    """Async iterator that takes too long between items."""
    yield "first"
    await asyncio.sleep(5)
    yield "second"


@pytest.mark.asyncio
async def test_timed_stream_timeout():
    """timed_stream should raise TimeoutError when deadline exceeded."""
    with pytest.raises(TimeoutError, match="timeout"):
        items = []
        async for item in timed_stream(_slow_iter(), timeout_seconds=0.1):
            items.append(item)


@pytest.mark.asyncio
async def test_timed_stream_completes_normally():
    """timed_stream should pass through items when within deadline."""
    items = []
    async for item in timed_stream(_async_iter([1, 2, 3]), timeout_seconds=5.0):
        items.append(item)
    assert items == [1, 2, 3]
