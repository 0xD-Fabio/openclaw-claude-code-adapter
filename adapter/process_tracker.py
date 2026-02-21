"""Track and manage Claude Code subprocess PIDs per agent."""

import asyncio
import logging
import os
import signal

logger = logging.getLogger(__name__)


class ProcessTracker:
    """Maps agent_id → set[int] (PIDs) for lifecycle management.

    Used to kill all Claude Code processes for an agent on session reset,
    and to clean up all processes on adapter shutdown.
    """

    def __init__(self) -> None:
        self._pids: dict[str, set[int]] = {}
        self._lock = asyncio.Lock()

    async def register(self, agent_id: str, pid: int) -> None:
        """Register a PID for an agent after client.connect()."""
        async with self._lock:
            if agent_id not in self._pids:
                self._pids[agent_id] = set()
            self._pids[agent_id].add(pid)
            logger.debug("Registered PID %d for agent %s", pid, agent_id[:8])

    async def unregister(self, agent_id: str, pid: int) -> None:
        """Unregister a PID after response completes."""
        async with self._lock:
            if agent_id in self._pids:
                self._pids[agent_id].discard(pid)
                if not self._pids[agent_id]:
                    del self._pids[agent_id]
            logger.debug("Unregistered PID %d for agent %s", pid, agent_id[:8])

    async def kill_agent_processes(self, agent_id: str) -> int:
        """Kill all tracked processes for an agent. Returns count killed."""
        async with self._lock:
            pids = self._pids.pop(agent_id, set())

        killed = 0
        for pid in pids:
            if _kill_process_tree(pid):
                killed += 1

        if killed:
            logger.info("Killed %d process(es) for agent %s", killed, agent_id[:8])
        return killed

    async def kill_all(self) -> int:
        """Kill all tracked processes (shutdown cleanup). Returns count killed."""
        async with self._lock:
            all_pids: dict[str, set[int]] = dict(self._pids)
            self._pids.clear()

        killed = 0
        for agent_id, pids in all_pids.items():
            for pid in pids:
                if _kill_process_tree(pid):
                    killed += 1

        if killed:
            logger.info("Shutdown: killed %d total process(es)", killed)
        return killed


def _kill_process_tree(pid: int) -> bool:
    """Kill a process and its children via process group.

    Sends SIGTERM first, waits briefly, then SIGKILL if needed.
    Returns True if the process was successfully signalled.
    """
    # Try process group kill first (gets sub-agents too)
    try:
        pgid = os.getpgid(pid)
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        return False
    except OSError:
        # Process group kill failed, try direct kill
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            return False
        except OSError:
            return False

    # Brief grace period, then SIGKILL
    import time
    time.sleep(0.5)

    try:
        pgid = os.getpgid(pid)
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, OSError):
        pass  # Already dead, good

    try:
        os.kill(pid, signal.SIGKILL)
    except (ProcessLookupError, OSError):
        pass  # Already dead, good

    return True
