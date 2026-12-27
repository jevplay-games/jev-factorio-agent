"""Read-only completion preflight for an existing native owner."""
from __future__ import annotations

import json
from pathlib import Path

from .memory import load_checkpoint_bytes
from .supervisor import Supervisor


class CompletionRefused(RuntimeError):
    """Completion is not established; the owner must stop and reconcile."""


def check_completion(checkpoint_path: Path, decision_bytes: bytes,
                     session_id: str, target: str) -> None:
    """Admit only the unchanged, typed, completed capture with no durable work.

    The caller must retain its writer lock and other source, attachment and
    cutoff checks throughout the decision and reporting boundary.
    """
    memory = None
    try:
        path = Path(checkpoint_path)
        if not isinstance(decision_bytes, bytes) or path.read_bytes() != decision_bytes:
            raise CompletionRefused("Checkpoint changed or is unavailable")
        memory = load_checkpoint_bytes(decision_bytes, session_id, target,
                                       checkpoint_path=path)
        checkpoint = json.loads(decision_bytes)
        if memory.status != "completed":
            raise CompletionRefused("Checkpoint is not completed")
        # Even a terminal disposition can precede provider acknowledgment.
        if memory.async_decision is not None:
            raise CompletionRefused("Async decision still requires reconciliation")
        if any(getattr(memory, field, None) is not None for field in
               ("coal_funding", "solid_funding", "capital_investment")):
            raise CompletionRefused("Project funding or investment remains live")
        if any(project['status'] != 'qualified' for project in
               getattr(memory, 'successor_projects', {}).values()):
            raise CompletionRefused("Successor project remains unresolved")
        if Supervisor.has_unresolved_work(checkpoint, path):
            raise CompletionRefused("Checkpoint has unresolved work")
        if path.read_bytes() != decision_bytes:
            raise CompletionRefused("Checkpoint changed during validation")
    except CompletionRefused:
        raise
    except Exception as error:
        raise CompletionRefused("Checkpoint or its evidence is invalid or unavailable") from error
    finally:
        index = getattr(memory, "_blocked_recovery_archive_index", None)
        if index is not None:
            try:
                index.close()
            except Exception as error:
                raise CompletionRefused("Archive index could not be closed") from error
