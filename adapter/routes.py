"""FastAPI routes: POST /v1/chat/completions, GET /health, GET /v1/models."""

import logging
import time
from typing import Any

from claude_agent_sdk import CLIConnectionError, CLINotFoundError, ProcessError
from claude_agent_sdk.types import ResultMessage
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

from .config import AdapterConfig
from .errors import error_response, format_process_error
from .models import (
    ChatCompletionChoice,
    ChatCompletionRequest,
    ChatCompletionResponse,
    UsageInfo,
    generate_request_id,
)
from .process_tracker import ProcessTracker
from .sdk_runner import run_sdk_query
from .session import SessionManager, derive_agent_id
from .translator import collect_full_response, timed_stream, translate_stream

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post("/v1/chat/completions")
async def chat_completions(body: ChatCompletionRequest, request: Request) -> Any:
    """OpenAI-compatible chat completions endpoint.

    Translates to ClaudeSDKClient sessions and streams back SSE or JSON.
    """
    config: AdapterConfig = request.app.state.config
    session_mgr: SessionManager = request.app.state.session_manager
    tracker: ProcessTracker = request.app.state.process_tracker
    request_id = generate_request_id()

    agent_id = derive_agent_id(body.messages, body.user)
    session_id = await session_mgr.get_or_create_session(agent_id, body.messages)

    logger.info(
        "Request %s: agent=%s session=%s stream=%s",
        request_id,
        agent_id[:8],
        session_id[:8] if session_id else "new",
        body.stream,
    )

    try:
        raw_stream = run_sdk_query(
            messages=body.messages,
            agent_id=agent_id,
            session_id=session_id,
            config=config,
            tracker=tracker,
            model=body.model,
        )
        msg_stream = timed_stream(raw_stream, config.request_timeout_seconds)

        if body.stream:
            captured_result: list[Any] = []

            async def _capturing_stream():
                async for msg in msg_stream:
                    if isinstance(msg, ResultMessage):
                        captured_result.append(msg)
                    yield msg

            capturing = _capturing_stream()

            async def _sse_generator():
                async for line in translate_stream(capturing, request_id, body.model):
                    yield line

                if captured_result:
                    rm = captured_result[0]
                    await session_mgr.update_session_id(agent_id, rm.session_id)

            return StreamingResponse(
                _sse_generator(),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "Connection": "keep-alive",
                    "X-Request-Id": request_id,
                },
            )

        else:
            text, usage, tool_calls, result_msg = await collect_full_response(msg_stream)

            if result_msg:
                await session_mgr.update_session_id(agent_id, result_msg.session_id)
                if result_msg.usage:
                    raw = result_msg.usage
                    in_tok = raw.get("input_tokens", 0)
                    out_tok = raw.get("output_tokens", 0)
                    usage = UsageInfo(
                        prompt_tokens=in_tok,
                        completion_tokens=out_tok,
                        total_tokens=in_tok + out_tok,
                    )

            message: dict[str, Any] = {"role": "assistant", "content": text}
            finish_reason = "stop"
            if tool_calls:
                message["tool_calls"] = tool_calls
                finish_reason = "tool_calls"

            return ChatCompletionResponse(
                id=request_id,
                created=int(time.time()),
                model=body.model,
                choices=[
                    ChatCompletionChoice(
                        message=message,
                        finish_reason=finish_reason,
                    )
                ],
                usage=usage,
            )

    except TimeoutError:
        return error_response(
            504,
            f"Request timed out after {config.request_timeout_seconds}s",
            "timeout",
            request_id=request_id,
            agent_id=agent_id,
        )
    except CLINotFoundError:
        return error_response(
            503,
            "Claude CLI not found. Is claude-code installed?",
            "service_unavailable",
            request_id=request_id,
            agent_id=agent_id,
        )
    except CLIConnectionError as e:
        return error_response(
            502,
            f"Claude CLI connection error: {e}",
            "service_unavailable",
            request_id=request_id,
            agent_id=agent_id,
        )
    except ProcessError as e:
        return error_response(
            500,
            format_process_error(e),
            request_id=request_id,
            agent_id=agent_id,
        )
    except ValueError as e:
        return error_response(
            400, str(e), "invalid_request_error", request_id=request_id
        )
    except Exception:
        logger.exception("Unexpected error in chat_completions")
        return error_response(500, "Internal server error", request_id=request_id)


@router.get("/health")
async def health(request: Request) -> dict[str, Any]:
    """Health check endpoint."""
    session_mgr: SessionManager = request.app.state.session_manager
    session_count = await session_mgr.count_sessions()
    return {
        "status": "ok",
        "sessions": session_count,
        "model": request.app.state.config.claude_model,
    }


@router.get("/v1/models")
async def list_models(request: Request) -> dict[str, Any]:
    """OpenAI-compatible model listing."""
    config: AdapterConfig = request.app.state.config
    return {
        "object": "list",
        "data": [
            {
                "id": config.claude_model,
                "object": "model",
                "created": 0,
                "owned_by": "anthropic",
                "permission": [],
                "root": config.claude_model,
            }
        ],
    }


@router.delete("/v1/sessions/{agent_id}")
async def delete_session(agent_id: str, request: Request) -> dict[str, Any]:
    """Reset a session: kill processes and delete DB row."""
    session_mgr: SessionManager = request.app.state.session_manager
    tracker: ProcessTracker = request.app.state.process_tracker

    # Kill all running Claude Code processes for this agent
    processes_killed = await tracker.kill_agent_processes(agent_id)

    # Delete the session DB row
    found = await session_mgr.delete_session(agent_id)

    if found or processes_killed > 0:
        return {
            "status": "deleted",
            "agent_id": agent_id,
            "processes_killed": processes_killed,
        }
    return JSONResponse(
        status_code=404,
        content={
            "error": {
                "message": f"Session not found: {agent_id}",
                "type": "not_found",
            }
        },
    )
