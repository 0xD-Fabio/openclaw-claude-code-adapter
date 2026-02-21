"""Session manager: SQLite CRUD for agent_id → session_id mapping."""

import hashlib
import logging

import aiosqlite

from .models import ChatMessage

logger = logging.getLogger(__name__)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS sessions (
    agent_id            TEXT PRIMARY KEY,
    session_id          TEXT,
    system_prompt_hash  TEXT,
    created_at          TEXT DEFAULT (datetime('now')),
    updated_at          TEXT DEFAULT (datetime('now')),
    request_count       INTEGER DEFAULT 0
);
"""


def derive_agent_id(messages: list[ChatMessage], user: str | None = None) -> str:
    """Derive a stable agent_id from system prompt content.

    Each OpenClaw agent has a unique system prompt. Hashing it gives us
    a stable identifier without requiring any OpenClaw changes.
    """
    system_parts = [
        m.content
        for m in messages
        if m.role in ("system", "developer") and m.content
    ]
    if system_parts:
        combined = "\n".join(str(p) for p in system_parts)
        return hashlib.sha256(combined.encode()).hexdigest()[:16]
    if user:
        return f"user-{user}"
    return "default"


def _hash_system_prompt(messages: list[ChatMessage]) -> str:
    """Hash the system prompt for change detection."""
    system_parts = [
        m.content
        for m in messages
        if m.role in ("system", "developer") and m.content
    ]
    combined = "\n".join(str(p) for p in system_parts)
    return hashlib.sha256(combined.encode()).hexdigest()


class SessionManager:
    """Manages agent_id → session_id mappings in SQLite."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        self._db: aiosqlite.Connection | None = None

    async def initialize(self) -> None:
        self._db = await aiosqlite.connect(self.db_path)
        await self._db.execute(SCHEMA_SQL)
        await self._db.commit()

    async def close(self) -> None:
        if self._db:
            await self._db.close()
            self._db = None

    @property
    def db(self) -> aiosqlite.Connection:
        if self._db is None:
            raise RuntimeError("SessionManager not initialized — call initialize() first")
        return self._db

    async def get_session(self, agent_id: str) -> str | None:
        """Get the stored session_id for an agent, or None if no session exists."""
        cursor = await self.db.execute(
            "SELECT session_id FROM sessions WHERE agent_id = ?",
            (agent_id,),
        )
        row = await cursor.fetchone()
        return row[0] if row else None

    async def get_or_create_session(
        self, agent_id: str, messages: list[ChatMessage]
    ) -> str | None:
        """Get existing session_id or create a placeholder row.

        Returns the session_id (may be None if this is the first request).
        Detects system prompt changes and resets the session if needed.
        """
        prompt_hash = _hash_system_prompt(messages)

        cursor = await self.db.execute(
            "SELECT session_id, system_prompt_hash FROM sessions WHERE agent_id = ?",
            (agent_id,),
        )
        row = await cursor.fetchone()

        if row is not None:
            stored_session_id, stored_hash = row
            if stored_hash != prompt_hash:
                # System prompt changed — reset session
                logger.warning(
                    "System prompt changed for agent %s, resetting session", agent_id
                )
                await self.db.execute(
                    "UPDATE sessions SET session_id = NULL, system_prompt_hash = ?, "
                    "updated_at = datetime('now') WHERE agent_id = ?",
                    (prompt_hash, agent_id),
                )
                await self.db.commit()
                return None

            # Increment request count
            await self.db.execute(
                "UPDATE sessions SET request_count = request_count + 1, "
                "updated_at = datetime('now') WHERE agent_id = ?",
                (agent_id,),
            )
            await self.db.commit()
            return stored_session_id

        # First request — create placeholder
        await self.db.execute(
            "INSERT INTO sessions (agent_id, system_prompt_hash, request_count) VALUES (?, ?, 1)",
            (agent_id, prompt_hash),
        )
        await self.db.commit()
        return None

    async def update_session_id(self, agent_id: str, session_id: str) -> None:
        """Store the real session_id after the SDK returns a ResultMessage."""
        await self.db.execute(
            "UPDATE sessions SET session_id = ?, updated_at = datetime('now') WHERE agent_id = ?",
            (session_id, agent_id),
        )
        await self.db.commit()

    async def delete_session(self, agent_id: str) -> bool:
        """Delete a session, forcing a fresh one on next request. Returns True if found."""
        cursor = await self.db.execute(
            "DELETE FROM sessions WHERE agent_id = ?",
            (agent_id,),
        )
        await self.db.commit()
        return cursor.rowcount > 0

    async def count_sessions(self) -> int:
        """Count total tracked sessions."""
        cursor = await self.db.execute("SELECT COUNT(*) FROM sessions")
        row = await cursor.fetchone()
        return row[0] if row else 0
