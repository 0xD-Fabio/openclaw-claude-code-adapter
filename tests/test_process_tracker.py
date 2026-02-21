"""Tests for ProcessTracker."""

import asyncio
from unittest.mock import patch

import pytest

from adapter.process_tracker import ProcessTracker


@pytest.fixture
def tracker():
    return ProcessTracker()


@pytest.mark.asyncio
async def test_register_and_unregister(tracker):
    """Basic lifecycle: register a PID, then unregister it."""
    await tracker.register("agent-a", 1234)
    assert tracker._pids == {"agent-a": {1234}}

    await tracker.unregister("agent-a", 1234)
    assert tracker._pids == {}


@pytest.mark.asyncio
async def test_register_multiple_pids(tracker):
    """Multiple PIDs for the same agent."""
    await tracker.register("agent-a", 1000)
    await tracker.register("agent-a", 2000)
    assert tracker._pids["agent-a"] == {1000, 2000}

    await tracker.unregister("agent-a", 1000)
    assert tracker._pids["agent-a"] == {2000}


@pytest.mark.asyncio
async def test_unregister_nonexistent(tracker):
    """Unregistering a PID that was never registered does not error."""
    await tracker.unregister("no-such-agent", 9999)
    assert tracker._pids == {}


@pytest.mark.asyncio
async def test_kill_agent_nonexistent(tracker):
    """Killing processes for an unknown agent returns 0, no error."""
    result = await tracker.kill_agent_processes("no-such-agent")
    assert result == 0


@pytest.mark.asyncio
async def test_kill_agent_processes(tracker):
    """kill_agent_processes calls _kill_process_tree for each tracked PID."""
    await tracker.register("agent-a", 1000)
    await tracker.register("agent-a", 2000)

    with patch("adapter.process_tracker._kill_process_tree", return_value=True) as mock_kill:
        result = await tracker.kill_agent_processes("agent-a")

    assert result == 2
    assert mock_kill.call_count == 2
    killed_pids = {call.args[0] for call in mock_kill.call_args_list}
    assert killed_pids == {1000, 2000}
    # Agent should be removed from tracking
    assert "agent-a" not in tracker._pids


@pytest.mark.asyncio
async def test_kill_agent_partial_failure(tracker):
    """If some processes already exited, count only successful kills."""
    await tracker.register("agent-a", 1000)
    await tracker.register("agent-a", 2000)

    def side_effect(pid):
        return pid == 1000  # Only first succeeds

    with patch("adapter.process_tracker._kill_process_tree", side_effect=side_effect):
        result = await tracker.kill_agent_processes("agent-a")

    assert result == 1


@pytest.mark.asyncio
async def test_kill_all_clears_tracking(tracker):
    """kill_all kills everything and clears internal state."""
    await tracker.register("agent-a", 1000)
    await tracker.register("agent-b", 2000)
    await tracker.register("agent-b", 3000)

    with patch("adapter.process_tracker._kill_process_tree", return_value=True) as mock_kill:
        result = await tracker.kill_all()

    assert result == 3
    assert mock_kill.call_count == 3
    assert tracker._pids == {}


@pytest.mark.asyncio
async def test_concurrent_register(tracker):
    """Multiple async registrations don't corrupt state."""
    async def register_batch(agent_id, start_pid, count):
        for i in range(count):
            await tracker.register(agent_id, start_pid + i)

    await asyncio.gather(
        register_batch("agent-a", 1000, 10),
        register_batch("agent-a", 2000, 10),
        register_batch("agent-b", 3000, 5),
    )

    assert len(tracker._pids["agent-a"]) == 20
    assert len(tracker._pids["agent-b"]) == 5
