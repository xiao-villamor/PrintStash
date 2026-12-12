"""Host capacity and process-tree observation shared by native supervisors.

This owner imports no mesh loader, renderer or subprocess orchestrator.
"""

import os
from pathlib import Path

from app.core.native_settings import settings
from app.runtime.native_admission import Resources

# Only read with /proc, which exists only where sysconf does.
_PAGE_BYTES = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 0
_PF_FORKNOEXEC = 0x40  # Linux include/linux/sched.h


def memory_limit_bytes() -> int | None:
    """See :func:`app.core.host_memory.memory_limit_bytes`."""
    from app.core.host_memory import memory_limit_bytes as detected

    return detected()


def native_capacity() -> Resources:
    """Shared host capacity; independent from any currently admitted job."""
    from app.modules.media.native_budget import capacity

    return capacity(
        memory_limit_bytes(),
        settings.mesh_memory_budget_fraction,
        settings.max_render_jobs,
    )


def process_rss_bytes(pid: int) -> int | None:
    """Read one Linux process's resident set; unavailable platforms return None."""

    # statm's second field is the same resident page count status reports as
    # VmRSS, without formatting the whole status text on every sample.
    try:
        return int(Path(f"/proc/{pid}/statm").read_bytes().split()[1]) * _PAGE_BYTES
    except OSError, ValueError, IndexError:
        return None


def process_tree_rss_bytes(pid: int) -> int | None:
    """Resident memory of an admitted worker including its descendants."""
    pending = [pid]
    seen: set[int] = set()
    total = 0
    found = False
    while pending:
        current = pending.pop()
        if current in seen:
            continue
        seen.add(current)
        rss = process_rss_bytes(current)
        if rss is not None:
            total += rss
            found = True
        try:
            pending.extend(
                int(value)
                for value in Path(f"/proc/{current}/task/{current}/children")
                .read_text()
                .split()
            )
        except OSError, ValueError:
            # A process can exit between the two reads.
            continue
    return total if found else None


def _forked_without_exec(pid: int) -> bool:
    try:
        # Field 9 is flags. Field 2 (comm) can contain spaces and parentheses.
        fields = Path(f"/proc/{pid}/stat").read_bytes().rsplit(b")", 1)[1].split()
        flags = fields[6]
        return flags.isdigit() and bool(int(flags) & _PF_FORKNOEXEC)
    except OSError, IndexError, ValueError:
        # Without positive evidence of an inherited image, charge the RSS.
        return False


class WorkerRSS:
    """Sample one worker tree, excluding the parent's image during spawn."""

    def __init__(self, pid: int, *, spawned: bool) -> None:
        self.pid = pid
        self._check_exec = spawned

    def sample(self) -> int | None:
        # The first /proc snapshot can still describe the launching process.
        # Template forks run in the inherited image and must count immediately.
        if self._check_exec:
            self._check_exec = False
            if _forked_without_exec(self.pid):
                return None
        return process_tree_rss_bytes(self.pid)


def native_memory_budget_bytes() -> int:
    from app.runtime.native_runtime import current_permit

    permit = current_permit()
    if permit is not None:
        return permit.hard_bytes
    return native_capacity().bytes
