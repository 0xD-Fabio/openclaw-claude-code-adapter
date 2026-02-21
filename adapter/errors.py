"""Structured error responses in OpenAI format."""

from typing import Any

from fastapi.responses import JSONResponse


def error_response(
    status_code: int,
    message: str,
    error_type: str = "server_error",
    code: str | None = None,
    request_id: str | None = None,
    agent_id: str | None = None,
) -> JSONResponse:
    """Return an OpenAI-format error response with optional metadata."""
    body: dict[str, Any] = {
        "error": {
            "message": message,
            "type": error_type,
            "code": code,
        }
    }
    headers: dict[str, str] = {}
    if request_id:
        headers["X-Request-Id"] = request_id
    if agent_id:
        body["error"]["agent_id"] = agent_id

    return JSONResponse(status_code=status_code, content=body, headers=headers or None)


def format_process_error(e: Exception) -> str:
    """Extract stderr and exit_code from a ProcessError, truncated to 500 chars."""
    stderr = getattr(e, "stderr", None) or ""
    exit_code = getattr(e, "exit_code", None)

    parts = []
    if exit_code is not None:
        parts.append(f"exit_code={exit_code}")
    if stderr:
        truncated = stderr[:500] + ("..." if len(stderr) > 500 else "")
        parts.append(f"stderr={truncated}")

    if parts:
        return f"CLI process error: {'; '.join(parts)}"
    return f"CLI process error: {e}"
