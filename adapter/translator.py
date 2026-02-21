"""SSE translation: StreamEvent → OpenAI chat.completion.chunk format."""

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from claude_agent_sdk.types import (
    AssistantMessage,
    ResultMessage,
    StreamEvent,
    SystemMessage,
    UserMessage,
)

from .models import (
    UsageInfo,
    make_content_chunk,
    make_role_chunk,
    make_stop_chunk,
    make_tool_calls_chunk,
)

logger = logging.getLogger(__name__)


# --- Tool call types ---


@dataclass
class ToolCallInfo:
    """Tracks a single tool call being streamed."""

    index: int
    tool_use_id: str
    name: str
    arguments: str = ""


@dataclass
class ToolCallState:
    """Mutable state for tool call tracking within a stream."""

    active_tool: ToolCallInfo | None = None
    completed: list[ToolCallInfo] = field(default_factory=list)
    next_index: int = 0

    @property
    def had_tool_calls(self) -> bool:
        return len(self.completed) > 0 or self.active_tool is not None


# --- Stream event extractors ---


def _extract_text_delta(event_data: dict[str, Any]) -> str | None:
    """Extract text from a content_block_delta with text_delta type."""
    if event_data.get("type") != "content_block_delta":
        return None
    delta = event_data.get("delta", {})
    if delta.get("type") == "text_delta":
        return delta.get("text")
    return None


def _extract_usage(event_data: dict[str, Any]) -> dict[str, Any] | None:
    """Extract usage from message_delta events."""
    if event_data.get("type") == "message_delta":
        return event_data.get("usage")
    return None


def _is_message_stop(event_data: dict[str, Any]) -> bool:
    return event_data.get("type") == "message_stop"


def _extract_tool_use_start(event_data: dict[str, Any]) -> tuple[str, str] | None:
    """Extract (tool_use_id, name) from content_block_start type=tool_use."""
    if event_data.get("type") != "content_block_start":
        return None
    block = event_data.get("content_block", {})
    if block.get("type") == "tool_use":
        tool_id = block.get("id", "")
        name = block.get("name", "")
        if tool_id and name:
            return (tool_id, name)
    return None


def _extract_tool_input_delta(event_data: dict[str, Any]) -> str | None:
    """Extract partial_json from content_block_delta type=input_json_delta."""
    if event_data.get("type") != "content_block_delta":
        return None
    delta = event_data.get("delta", {})
    if delta.get("type") == "input_json_delta":
        return delta.get("partial_json")
    return None


def _is_content_block_stop(event_data: dict[str, Any]) -> bool:
    return event_data.get("type") == "content_block_stop"


# --- SSE formatting ---


def format_sse_line(data: dict[str, Any]) -> str:
    """Format a dict as an SSE data line."""
    return f"data: {json.dumps(data)}\n\n"


def format_sse_done() -> str:
    """Format the SSE [DONE] terminator."""
    return "data: [DONE]\n\n"


# --- Timeout wrapper ---


async def timed_stream(
    stream: AsyncIterator[Any], timeout_seconds: float
) -> AsyncIterator[Any]:
    """Wrap an async iterator with a deadline.

    Raises TimeoutError if the total elapsed time exceeds timeout_seconds.
    Each __anext__ call gets the remaining time as its timeout.
    """
    deadline = time.monotonic() + timeout_seconds
    aiter = stream.__aiter__()
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(
                f"Request exceeded {timeout_seconds}s timeout"
            )
        try:
            item = await asyncio.wait_for(aiter.__anext__(), timeout=remaining)
            yield item
        except StopAsyncIteration:
            break
        except TimeoutError:
            raise TimeoutError(
                f"Request exceeded {timeout_seconds}s timeout"
            ) from None


# --- Stream translation ---


async def translate_stream(
    messages: AsyncIterator[Any],
    request_id: str,
    model: str,
) -> AsyncIterator[str]:
    """Translate SDK message stream into OpenAI SSE lines.

    Yields SSE-formatted strings ready for StreamingResponse.
    The caller is responsible for extracting the ResultMessage
    from the return value for session_id / usage tracking.
    """
    # Emit role chunk first
    yield format_sse_line(make_role_chunk(request_id, model))

    usage_info = UsageInfo()
    tool_state = ToolCallState()

    async for msg in messages:
        if isinstance(msg, StreamEvent):
            event_data = msg.event

            # Tool use start → emit tool_calls chunk with function name
            tool_start = _extract_tool_use_start(event_data)
            if tool_start:
                tool_id, tool_name = tool_start
                tool_info = ToolCallInfo(
                    index=tool_state.next_index,
                    tool_use_id=tool_id,
                    name=tool_name,
                )
                tool_state.active_tool = tool_info
                tool_state.next_index += 1
                yield format_sse_line(
                    make_tool_calls_chunk(
                        request_id,
                        model,
                        tool_call_index=tool_info.index,
                        tool_call_id=tool_id,
                        function_name=tool_name,
                    )
                )
                continue

            # Tool input delta → emit tool_calls chunk with arguments
            tool_input = _extract_tool_input_delta(event_data)
            if tool_input is not None and tool_state.active_tool:
                tool_state.active_tool.arguments += tool_input
                yield format_sse_line(
                    make_tool_calls_chunk(
                        request_id,
                        model,
                        tool_call_index=tool_state.active_tool.index,
                        tool_call_id=tool_state.active_tool.tool_use_id,
                        arguments_delta=tool_input,
                    )
                )
                continue

            # Content block stop → finalize active tool call
            if _is_content_block_stop(event_data) and tool_state.active_tool:
                tool_state.completed.append(tool_state.active_tool)
                tool_state.active_tool = None
                continue

            # Text content deltas → content chunks
            text = _extract_text_delta(event_data)
            if text:
                yield format_sse_line(make_content_chunk(request_id, model, text))
                continue

            # Usage from message_delta
            raw_usage = _extract_usage(event_data)
            if raw_usage:
                usage_info = UsageInfo(
                    prompt_tokens=raw_usage.get("input_tokens", 0),
                    completion_tokens=raw_usage.get("output_tokens", 0),
                    total_tokens=raw_usage.get("input_tokens", 0)
                    + raw_usage.get("output_tokens", 0),
                )
                continue

            # message_stop — we wait for ResultMessage for the final chunk
            if _is_message_stop(event_data):
                continue

        elif isinstance(msg, ResultMessage):
            # Extract usage from ResultMessage if we didn't get it from stream events
            if msg.usage and usage_info.total_tokens == 0:
                raw = msg.usage
                usage_info = UsageInfo(
                    prompt_tokens=raw.get("input_tokens", 0),
                    completion_tokens=raw.get("output_tokens", 0),
                    total_tokens=raw.get("input_tokens", 0)
                    + raw.get("output_tokens", 0),
                )
            break

        elif isinstance(msg, (AssistantMessage, UserMessage, SystemMessage)):
            # Full-turn summaries — skip, we already streamed the deltas
            continue

        else:
            logger.debug("Unhandled message type: %s", type(msg).__name__)

    # Determine finish_reason based on whether tools were called
    finish_reason = "tool_calls" if tool_state.had_tool_calls else "stop"

    yield format_sse_line(
        make_stop_chunk(request_id, model, usage_info, finish_reason)
    )
    yield format_sse_done()


async def collect_full_response(
    messages: AsyncIterator[Any],
) -> tuple[str, UsageInfo, list[dict[str, Any]], ResultMessage | None]:
    """Collect the full text response for non-streaming mode.

    Returns (text, usage, tool_calls, result_message).
    """
    text_parts: list[str] = []
    usage_info = UsageInfo()
    result_message: ResultMessage | None = None
    tool_state = ToolCallState()

    async for msg in messages:
        if isinstance(msg, StreamEvent):
            event_data = msg.event

            # Tool use tracking
            tool_start = _extract_tool_use_start(event_data)
            if tool_start:
                tool_id, tool_name = tool_start
                tool_info = ToolCallInfo(
                    index=tool_state.next_index,
                    tool_use_id=tool_id,
                    name=tool_name,
                )
                tool_state.active_tool = tool_info
                tool_state.next_index += 1
                continue

            tool_input = _extract_tool_input_delta(event_data)
            if tool_input is not None and tool_state.active_tool:
                tool_state.active_tool.arguments += tool_input
                continue

            if _is_content_block_stop(event_data) and tool_state.active_tool:
                tool_state.completed.append(tool_state.active_tool)
                tool_state.active_tool = None
                continue

            text = _extract_text_delta(event_data)
            if text:
                text_parts.append(text)

            raw_usage = _extract_usage(event_data)
            if raw_usage:
                usage_info = UsageInfo(
                    prompt_tokens=raw_usage.get("input_tokens", 0),
                    completion_tokens=raw_usage.get("output_tokens", 0),
                    total_tokens=raw_usage.get("input_tokens", 0)
                    + raw_usage.get("output_tokens", 0),
                )
        elif isinstance(msg, ResultMessage):
            result_message = msg
            if result_message.usage and usage_info.total_tokens == 0:
                raw = result_message.usage
                usage_info = UsageInfo(
                    prompt_tokens=raw.get("input_tokens", 0),
                    completion_tokens=raw.get("output_tokens", 0),
                    total_tokens=raw.get("input_tokens", 0)
                    + raw.get("output_tokens", 0),
                )
            break
        elif isinstance(msg, (AssistantMessage, UserMessage, SystemMessage)):
            continue

    # Build tool_calls list for non-streaming response
    tool_calls = [
        {
            "id": tc.tool_use_id,
            "type": "function",
            "function": {"name": tc.name, "arguments": tc.arguments},
        }
        for tc in tool_state.completed
    ]

    return "".join(text_parts), usage_info, tool_calls, result_message
