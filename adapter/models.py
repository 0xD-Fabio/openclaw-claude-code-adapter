"""Pydantic models for OpenAI-compatible request/response shapes."""

import time
import uuid
from typing import Any

from pydantic import BaseModel

# --- Request models ---


class ChatMessage(BaseModel):
    role: str  # system | user | assistant | tool | developer
    content: str | list[dict[str, Any]] | None = None
    name: str | None = None
    tool_call_id: str | None = None
    tool_calls: list[dict[str, Any]] | None = None


class ChatCompletionRequest(BaseModel):
    model: str = "claude-sonnet-4-6"
    messages: list[ChatMessage]
    stream: bool = False
    temperature: float | None = None  # Ignored — Claude Code controls this
    max_tokens: int | None = None  # Ignored
    user: str | None = None  # Fallback for agent_id derivation


# --- Response models ---


class UsageInfo(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class ChatCompletionChoice(BaseModel):
    index: int = 0
    message: dict[str, Any]
    finish_reason: str | None = "stop"


class ChatCompletionResponse(BaseModel):
    id: str
    object: str = "chat.completion"
    created: int
    model: str
    choices: list[ChatCompletionChoice]
    usage: UsageInfo


# --- SSE chunk helpers ---


def _make_chunk_base(request_id: str, model: str) -> dict[str, Any]:
    return {
        "id": request_id,
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
    }


def make_role_chunk(request_id: str, model: str) -> dict[str, Any]:
    """First chunk: announces the assistant role."""
    chunk = _make_chunk_base(request_id, model)
    chunk["choices"] = [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}]
    return chunk


def make_content_chunk(request_id: str, model: str, text: str) -> dict[str, Any]:
    """Content delta chunk."""
    chunk = _make_chunk_base(request_id, model)
    chunk["choices"] = [{"index": 0, "delta": {"content": text}, "finish_reason": None}]
    return chunk


def make_stop_chunk(
    request_id: str,
    model: str,
    usage: UsageInfo | None = None,
    finish_reason: str = "stop",
) -> dict[str, Any]:
    """Final chunk with finish_reason."""
    chunk = _make_chunk_base(request_id, model)
    chunk["choices"] = [{"index": 0, "delta": {}, "finish_reason": finish_reason}]
    if usage:
        chunk["usage"] = usage.model_dump()
    return chunk


def make_tool_calls_chunk(
    request_id: str,
    model: str,
    tool_call_index: int,
    tool_call_id: str,
    function_name: str | None = None,
    arguments_delta: str | None = None,
) -> dict[str, Any]:
    """Tool call delta chunk (Standard tier)."""
    chunk = _make_chunk_base(request_id, model)
    tool_call: dict[str, Any] = {"index": tool_call_index}
    if function_name is not None:
        tool_call["id"] = tool_call_id
        tool_call["type"] = "function"
        tool_call["function"] = {"name": function_name, "arguments": ""}
    elif arguments_delta is not None:
        tool_call["function"] = {"arguments": arguments_delta}
    chunk["choices"] = [
        {"index": 0, "delta": {"tool_calls": [tool_call]}, "finish_reason": None}
    ]
    return chunk


def generate_request_id() -> str:
    return f"chatcmpl-{uuid.uuid4().hex[:24]}"
