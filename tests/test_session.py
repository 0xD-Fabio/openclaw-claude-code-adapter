"""Tests for SessionManager SQLite CRUD."""

import pytest

from adapter.models import ChatMessage
from adapter.session import SessionManager, derive_agent_id


@pytest.fixture
async def session_mgr(tmp_path):
    """Create a SessionManager with a temp database."""
    db_path = str(tmp_path / "test_sessions.db")
    mgr = SessionManager(db_path)
    await mgr.initialize()
    yield mgr
    await mgr.close()


def _make_messages(system: str = "You are a helpful agent", user: str = "hello"):
    return [
        ChatMessage(role="system", content=system),
        ChatMessage(role="user", content=user),
    ]


# --- derive_agent_id tests ---


def test_derive_agent_id_from_system_prompt():
    msgs = _make_messages("You are agent Alpha")
    agent_id = derive_agent_id(msgs)
    assert len(agent_id) == 16
    # Same system prompt → same id
    msgs2 = _make_messages("You are agent Alpha")
    assert derive_agent_id(msgs2) == agent_id


def test_derive_agent_id_different_prompts():
    id1 = derive_agent_id(_make_messages("Agent A"))
    id2 = derive_agent_id(_make_messages("Agent B"))
    assert id1 != id2


def test_derive_agent_id_from_user_field():
    msgs = [ChatMessage(role="user", content="hi")]
    agent_id = derive_agent_id(msgs, user="bob")
    assert agent_id == "user-bob"


def test_derive_agent_id_fallback():
    msgs = [ChatMessage(role="user", content="hi")]
    assert derive_agent_id(msgs) == "default"


def test_derive_agent_id_developer_role():
    msgs = [
        ChatMessage(role="developer", content="System instructions here"),
        ChatMessage(role="user", content="hi"),
    ]
    agent_id = derive_agent_id(msgs)
    assert len(agent_id) == 16


# --- SessionManager CRUD tests ---


async def test_get_session_empty(session_mgr):
    result = await session_mgr.get_session("nonexistent")
    assert result is None


async def test_get_or_create_first_request(session_mgr):
    msgs = _make_messages()
    agent_id = derive_agent_id(msgs)
    session_id = await session_mgr.get_or_create_session(agent_id, msgs)
    assert session_id is None  # First request, no session yet


async def test_update_and_get_session(session_mgr):
    msgs = _make_messages()
    agent_id = derive_agent_id(msgs)
    await session_mgr.get_or_create_session(agent_id, msgs)

    await session_mgr.update_session_id(agent_id, "sdk-session-123")

    session_id = await session_mgr.get_or_create_session(agent_id, msgs)
    assert session_id == "sdk-session-123"


async def test_system_prompt_change_resets_session(session_mgr):
    msgs1 = _make_messages("Agent v1")
    agent_id = derive_agent_id(msgs1)
    await session_mgr.get_or_create_session(agent_id, msgs1)
    await session_mgr.update_session_id(agent_id, "session-v1")

    # Same agent_id but different system prompt content
    msgs2 = _make_messages("Agent v2")
    session_id = await session_mgr.get_or_create_session(agent_id, msgs2)
    assert session_id is None  # Session was reset


async def test_delete_session(session_mgr):
    msgs = _make_messages()
    agent_id = derive_agent_id(msgs)
    await session_mgr.get_or_create_session(agent_id, msgs)
    await session_mgr.update_session_id(agent_id, "session-to-delete")

    found = await session_mgr.delete_session(agent_id)
    assert found is True

    result = await session_mgr.get_session(agent_id)
    assert result is None


async def test_delete_nonexistent_session(session_mgr):
    found = await session_mgr.delete_session("nonexistent")
    assert found is False


async def test_count_sessions(session_mgr):
    assert await session_mgr.count_sessions() == 0

    for i in range(3):
        msgs = _make_messages(f"Agent {i}")
        agent_id = derive_agent_id(msgs)
        await session_mgr.get_or_create_session(agent_id, msgs)

    assert await session_mgr.count_sessions() == 3


async def test_request_count_increments(session_mgr):
    msgs = _make_messages()
    agent_id = derive_agent_id(msgs)

    await session_mgr.get_or_create_session(agent_id, msgs)
    await session_mgr.update_session_id(agent_id, "sess-1")

    await session_mgr.get_or_create_session(agent_id, msgs)
    await session_mgr.get_or_create_session(agent_id, msgs)

    cursor = await session_mgr.db.execute(
        "SELECT request_count FROM sessions WHERE agent_id = ?", (agent_id,)
    )
    row = await cursor.fetchone()
    assert row[0] == 3  # 1 initial + 2 increments


async def test_initialize_idempotent(tmp_path):
    """Running initialize twice should not fail."""
    db_path = str(tmp_path / "migration_test.db")
    mgr1 = SessionManager(db_path)
    await mgr1.initialize()
    await mgr1.close()

    mgr2 = SessionManager(db_path)
    await mgr2.initialize()  # Should not raise
    await mgr2.close()
