"""Let a cancelled run finish its essential work, for a limited time.

A cancel must not lose what a run knows about posts it sent, and must not hang on a slow
database or publisher either. ``GracefulStop`` absorbs every cancel that lands while such work is
awaited; the time limit starts at the first one, and the caller re-raises it afterwards.
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine, Iterable
from typing import Any, TypeVar

from publisher_v2.utils.logging import now_monotonic

# Not `finish[T]`: the pydocstyle hook cannot parse that syntax.
_T = TypeVar("_T")


def _retrieve_outcome(task: asyncio.Task[Any]) -> None:
    """Take the outcome of a task nobody awaits any more, so asyncio does not report it as lost."""
    if not task.cancelled():
        task.exception()


class GracefulStop:
    """The cancellation of one run: whether it was cancelled, and how long it may still work."""

    def __init__(self, limit_seconds: float) -> None:
        """Set how long the run may go on after a cancel; without a cancel nothing is limited."""
        self._limit = limit_seconds
        self._cancel: asyncio.CancelledError | None = None
        self._cancelled_at = 0.0

    @property
    def cancelled(self) -> bool:
        """Whether the run was cancelled."""
        return self._cancel is not None

    def begin(self, cancel: asyncio.CancelledError) -> None:
        """Note the first cancel and start the limit; later calls change nothing."""
        if self._cancel is None:
            self._cancel = cancel
            self._cancelled_at = now_monotonic()

    def raise_if_cancelled(self) -> None:
        """Let an absorbed cancel propagate."""
        if self._cancel is not None:
            raise self._cancel

    def _remaining(self, share: float) -> float | None:
        if self._cancel is None:
            return None
        return max(0.0, self._cancelled_at + self._limit * share - now_monotonic())

    async def wait(self, tasks: Iterable[asyncio.Task[Any]], *, share: float = 1.0) -> None:
        """Wait until every task has ended or, after a cancel, until the limit is reached.

        Args:
            tasks: The tasks to wait for. One that is still running at the limit is left running;
                its outcome is retrieved when it ends.
            share: The part of the limit this wait may use up, to keep time for the work after it.
        """
        pending = {task for task in tasks if not task.done()}
        while pending:
            remaining = self._remaining(share)
            if remaining == 0.0:
                break
            try:
                _, pending = await asyncio.wait(pending, timeout=remaining)
            except asyncio.CancelledError as cancel:
                self.begin(cancel)
                pending = {task for task in pending if not task.done()}
        for task in pending:
            task.add_done_callback(_retrieve_outcome)

    async def finish(self, work: Coroutine[Any, Any, _T], *, share: float = 1.0) -> _T | None:
        """Run ``work`` to its end, whatever cancels arrive; None when it was stopped at the limit."""
        task = asyncio.create_task(work)
        await self.wait([task], share=share)
        if not task.done():
            task.cancel()
            return None
        return task.result()
