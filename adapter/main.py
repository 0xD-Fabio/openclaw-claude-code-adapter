"""FastAPI application entry point."""

import logging
import os
from contextlib import asynccontextmanager
from typing import Any

# Claude Code sets CLAUDECODE in its environment; the SDK refuses to launch
# a nested CLI if this var is present. Strip it early so the adapter can
# spawn the claude CLI as a subprocess without hitting the nesting guard.
os.environ.pop("CLAUDECODE", None)

from fastapi import FastAPI

from .config import AdapterConfig
from .logging_config import configure_logging
from .routes import router
from .session import SessionManager
from .process_tracker import ProcessTracker

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> Any:
    """Manage application lifecycle: init/close SessionManager and ProcessTracker."""
    config = AdapterConfig()
    configure_logging(config.log_level)
    app.state.config = config

    session_mgr = SessionManager(config.db_path)
    await session_mgr.initialize()
    app.state.session_manager = session_mgr

    tracker = ProcessTracker()
    app.state.process_tracker = tracker

    logger.info(
        "Adapter started: port=%d model=%s db=%s workspace=%s state=%s",
        config.port,
        config.claude_model,
        config.db_path,
        config.workspace_dir,
        config.state_base_dir,
    )

    yield

    await tracker.kill_all()
    await session_mgr.close()
    logger.info("Adapter shut down")


app = FastAPI(
    title="Claude Code Adapter",
    description="OpenAI-compatible adapter for Claude Code via claude-agent-sdk",
    version="0.1.0",
    lifespan=lifespan,
)

app.include_router(router)


def main() -> None:
    """CLI entry point for running the adapter."""
    import uvicorn

    cfg = AdapterConfig()
    configure_logging(cfg.log_level)
    uvicorn.run(
        "adapter.main:app",
        host=cfg.host,
        port=cfg.port,
        log_level=cfg.log_level.lower(),
    )


if __name__ == "__main__":
    main()
