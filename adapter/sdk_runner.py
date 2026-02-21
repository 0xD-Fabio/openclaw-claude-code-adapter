"""ClaudeSDKClient lifecycle: create, connect, query, stream, cleanup."""

import logging
import os

from claude_agent_sdk import (
    ClaudeSDKClient,
    CLIConnectionError,
    CLINotFoundError,
    ProcessError,
)
from claude_agent_sdk._errors import MessageParseError
from claude_agent_sdk._internal import message_parser as _mp
from claude_agent_sdk.types import ClaudeAgentOptions

from .config import AdapterConfig
from .models import ChatMessage
from .process_tracker import ProcessTracker

logger = logging.getLogger(__name__)

# --- SDK compatibility shim ---
#
# Claude CLI 2.x sends message types (e.g. "rate_limit_event") that
# claude-agent-sdk 0.1.39 does not yet recognise.  The default parser
# raises MessageParseError for unknown types, which bubbles up as an
# unhandled 500.  We patch it here to log-and-skip unknown types so
# the stream can continue until the CLI returns its "result" message.

_original_parse = _mp.parse_message


def _tolerant_parse(data: dict) -> object:
    try:
        return _original_parse(data)
    except MessageParseError as exc:
        msg_type = data.get("type", "<unknown>") if isinstance(data, dict) else "<non-dict>"
        logger.debug("Skipping unrecognised CLI message type %r: %s", msg_type, exc)
        return None  # receive_messages yields None; translator's else-branch skips it


_mp.parse_message = _tolerant_parse


def _extract_system_prompt(messages: list[ChatMessage]) -> str:
    """Concatenate all system/developer messages into a single system prompt."""
    parts = []
    for m in messages:
        if m.role in ("system", "developer") and m.content:
            if isinstance(m.content, str):
                parts.append(m.content)
            elif isinstance(m.content, list):
                for block in m.content:
                    if isinstance(block, dict) and block.get("type") == "text":
                        parts.append(block["text"])
    return "\n\n".join(parts)


def _extract_last_user_message(messages: list[ChatMessage]) -> str:
    """Extract the last user message content.

    OpenClaw sends full history on every request. Since Claude SDK
    handles history via session resume, we only need the latest user message.
    """
    for m in reversed(messages):
        if m.role == "user" and m.content:
            if isinstance(m.content, str):
                return m.content
            if isinstance(m.content, list):
                text_parts = []
                for block in m.content:
                    if isinstance(block, dict) and block.get("type") == "text":
                        text_parts.append(block["text"])
                if text_parts:
                    return "\n".join(text_parts)
    return ""


async def run_sdk_query(
    messages: list[ChatMessage],
    agent_id: str,
    session_id: str | None,
    config: AdapterConfig,
    tracker: ProcessTracker | None = None,
    model: str | None = None,
) -> None:
    """Create a ClaudeSDKClient, send the query, yield messages.

    Creates a fresh client per request. Uses `resume=session_id` from SQLite
    to maintain conversation continuity.

    Yields Message objects (StreamEvent, AssistantMessage, ResultMessage, etc.)
    """
    system_prompt = _extract_system_prompt(messages)
    user_prompt = _extract_last_user_message(messages)

    if not user_prompt:
        raise ValueError("No user message found in request")

    # Per-agent workspace isolation
    # Each agent gets its own working directory so tool operations don't collide.
    # Auth stays in the default ~/.claude/ config dir (OAuth tokens live there).
    # --no-session-persistence prevents Claude Code from maintaining its own
    # session state that could conflict with the adapter's SQLite tracking.
    agent_workspace = os.path.join(config.workspace_dir, agent_id)
    os.makedirs(agent_workspace, exist_ok=True)

    options = ClaudeAgentOptions(
        include_partial_messages=True,
        system_prompt=system_prompt if system_prompt else None,
        model=model or config.claude_model,
        permission_mode="bypassPermissions",
        resume=session_id,
        cwd=agent_workspace,
        max_turns=25,
        cli_path=config.claude_cli_path,
    )

    client = ClaudeSDKClient(options=options)
    pid: int | None = None

    try:
        await client.connect()

        # Track the CLI process PID for lifecycle management
        if tracker is not None:
            try:
                pid = client._transport._process.pid  # type: ignore[attr-defined]
                await tracker.register(agent_id, pid)
            except AttributeError:
                logger.warning("Could not extract PID from SDK client; skipping process tracking")

        await client.query(user_prompt)

        async for msg in client.receive_response():
            yield msg

    except CLINotFoundError:
        logger.error("Claude CLI not found. Is claude-code installed?")
        raise
    except CLIConnectionError as e:
        logger.error("CLI connection error: %s", e)
        raise
    except ProcessError as e:
        logger.error("CLI process error: %s", e)
        raise
    finally:
        if tracker is not None and pid is not None:
            await tracker.unregister(agent_id, pid)
        try:
            await client.disconnect()
        except Exception:
            logger.debug("Error during client disconnect", exc_info=True)
