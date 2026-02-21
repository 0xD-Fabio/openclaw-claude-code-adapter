"""Tests for Pydantic models and SSE chunk helpers."""

import json

from adapter.models import (
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
    UsageInfo,
    generate_request_id,
    make_content_chunk,
    make_role_chunk,
    make_stop_chunk,
    make_tool_calls_chunk,
)


def test_chat_message_minimal():
    msg = ChatMessage(role="user", content="hello")
    assert msg.role == "user"
    assert msg.content == "hello"
    assert msg.name is None


def test_chat_message_system():
    msg = ChatMessage(role="system", content="You are helpful")
    assert msg.role == "system"


def test_chat_message_with_content_blocks():
    msg = ChatMessage(
        role="user",
        content=[{"type": "text", "text": "hello"}],
    )
    assert isinstance(msg.content, list)


def test_chat_completion_request_defaults():
    req = ChatCompletionRequest(
        messages=[ChatMessage(role="user", content="hi")]
    )
    assert req.model == "claude-sonnet-4-6"
    assert req.stream is False
    assert req.temperature is None
    assert req.user is None


def test_chat_completion_request_streaming():
    req = ChatCompletionRequest(
        model="claude-opus-4-6",
        messages=[ChatMessage(role="user", content="hi")],
        stream=True,
    )
    assert req.stream is True
    assert req.model == "claude-opus-4-6"


def test_chat_completion_response():
    resp = ChatCompletionResponse(
        id="chatcmpl-abc123",
        created=1700000000,
        model="claude-sonnet-4-6",
        choices=[{
            "index": 0,
            "message": {"role": "assistant", "content": "hi"},
            "finish_reason": "stop",
        }],
        usage=UsageInfo(prompt_tokens=10, completion_tokens=5, total_tokens=15),
    )
    assert resp.object == "chat.completion"
    assert resp.choices[0].finish_reason == "stop"


def test_generate_request_id():
    rid = generate_request_id()
    assert rid.startswith("chatcmpl-")
    assert len(rid) > 10


def test_make_role_chunk():
    chunk = make_role_chunk("req-1", "claude-sonnet-4-6")
    assert chunk["object"] == "chat.completion.chunk"
    assert chunk["choices"][0]["delta"]["role"] == "assistant"
    assert chunk["choices"][0]["finish_reason"] is None


def test_make_content_chunk():
    chunk = make_content_chunk("req-1", "claude-sonnet-4-6", "Hello")
    assert chunk["choices"][0]["delta"]["content"] == "Hello"
    assert chunk["choices"][0]["finish_reason"] is None


def test_make_stop_chunk_no_usage():
    chunk = make_stop_chunk("req-1", "claude-sonnet-4-6")
    assert chunk["choices"][0]["finish_reason"] == "stop"
    assert chunk["choices"][0]["delta"] == {}
    assert "usage" not in chunk


def test_make_stop_chunk_with_usage():
    usage = UsageInfo(prompt_tokens=100, completion_tokens=50, total_tokens=150)
    chunk = make_stop_chunk("req-1", "claude-sonnet-4-6", usage)
    assert chunk["usage"]["prompt_tokens"] == 100
    assert chunk["usage"]["total_tokens"] == 150


def test_make_tool_calls_chunk_start():
    chunk = make_tool_calls_chunk(
        "req-1", "claude-sonnet-4-6",
        tool_call_index=0,
        tool_call_id="call_abc",
        function_name="Bash",
    )
    tc = chunk["choices"][0]["delta"]["tool_calls"][0]
    assert tc["id"] == "call_abc"
    assert tc["function"]["name"] == "Bash"


def test_make_tool_calls_chunk_args_delta():
    chunk = make_tool_calls_chunk(
        "req-1", "claude-sonnet-4-6",
        tool_call_index=0,
        tool_call_id="call_abc",
        arguments_delta='{"command": "ls"}',
    )
    tc = chunk["choices"][0]["delta"]["tool_calls"][0]
    assert tc["function"]["arguments"] == '{"command": "ls"}'


def test_sse_chunk_serializable():
    """All chunk helpers should produce JSON-serializable dicts."""
    chunks = [
        make_role_chunk("r", "m"),
        make_content_chunk("r", "m", "text"),
        make_stop_chunk("r", "m"),
        make_tool_calls_chunk("r", "m", 0, "id", function_name="Bash"),
    ]
    for chunk in chunks:
        # Should not raise
        serialized = json.dumps(chunk)
        assert isinstance(serialized, str)
