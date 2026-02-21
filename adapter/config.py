"""Adapter configuration from environment variables."""

from pydantic_settings import BaseSettings


class AdapterConfig(BaseSettings):
    """Configuration loaded from environment variables."""

    model_config = {"env_prefix": "ADAPTER_"}

    # Server
    port: int = 8080
    host: str = "0.0.0.0"

    # SQLite
    db_path: str = "./adapter_sessions.db"

    # Claude SDK
    claude_model: str = "claude-sonnet-4-6"
    claude_cli_path: str | None = None
    workspace_dir: str = "/tmp/claude-adapter"
    state_base_dir: str = "/tmp/claude-adapter-state"

    # Timeouts
    request_timeout_seconds: int = 120

    # Logging
    log_level: str = "INFO"
