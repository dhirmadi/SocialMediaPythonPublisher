"""Debounced background catalog sync (PUB-131 phase 2, AC21).

One background task per tenant. Each request pushes that tenant's deadline to ``now + debounce``;
the task sleeps until the deadline has passed, then runs the supplied coroutine function once.
Requests that arrive during a run queue exactly one follow-up. A run that finds the tenant lock
held is retried after ``retry_seconds``, up to ``max_lock_retries`` times. Failures log a WARNING
(``describe_error`` only) and never propagate. ``sleep`` and ``monotonic`` are injectable so tests
need no real waiting.
"""

from __future__ import annotations

import asyncio
import contextvars
import dataclasses
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from publisher_v2.utils.logging import describe_error, log_json

logger = logging.getLogger("publisher_v2.catalog_sync")

SyncRun = Callable[[], Awaitable[Any]]


@dataclasses.dataclass
class _TenantState:
    tenant: str
    run: SyncRun
    deadline: float
    task: asyncio.Task[None] | None = None
    running: bool = False
    follow_up: bool = False


class CatalogSyncScheduler:
    """Per-tenant debounce, single-flight and follow-up for background catalog syncs."""

    def __init__(
        self,
        debounce_seconds: float,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        retry_seconds: float = 30.0,
        max_lock_retries: int = 120,
    ) -> None:
        """Set the quiet period, the clock functions and the lock-held retry policy."""
        self._debounce = debounce_seconds
        self._sleep = sleep
        self._monotonic = monotonic
        self._retry_seconds = retry_seconds
        self._max_lock_retries = max_lock_retries
        self._states: dict[str, _TenantState] = {}
        self._tasks: set[asyncio.Task[None]] = set()  # strong references: the loop only keeps weak ones
        self._closed = False

    def request(self, tenant: str, run: SyncRun) -> None:
        """Ask for a sync of ``tenant``; returns at once. Needs a running event loop."""
        if self._closed:
            return
        deadline = self._monotonic() + self._debounce
        state = self._states.get(tenant)
        if state is None:
            state = self._states[tenant] = _TenantState(tenant=tenant, run=run, deadline=deadline)
        state.run, state.deadline = run, deadline
        if state.task is not None and not state.task.done():
            if state.running:
                state.follow_up = True
            return
        # An empty context: the sync outlives the request that asked for it and must not log under its ID.
        task = asyncio.get_running_loop().create_task(self._loop(state), context=contextvars.Context())
        state.task = task
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def wait_idle(self) -> None:
        """Return once no task is waiting or running."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def aclose(self) -> None:
        """Cancel every waiting or running task and wait for them to end."""
        self._closed = True
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _loop(self, state: _TenantState) -> None:
        try:
            while True:
                while (remaining := state.deadline - self._monotonic()) > 0:
                    await self._sleep(remaining)
                state.follow_up = False
                await self._run_with_retries(state)
                if not state.follow_up:
                    return
        finally:
            # No await between the last follow-up check and here, so no request slips in. Dropping the
            # state releases the service the run closure holds (it may be evicted from the tenant cache).
            if self._states.get(state.tenant) is state:
                del self._states[state.tenant]

    async def _run_with_retries(self, state: _TenantState) -> None:
        retries = 0
        while True:
            state.running = True
            try:
                outcome = await state.run()
            except Exception as exc:
                log_json(logger, logging.WARNING, "catalog_sync_failed", error=describe_error(exc))
                return
            finally:
                state.running = False
            if outcome is None:
                return
            if getattr(outcome, "lock_held", False):
                retries += 1
                if retries > self._max_lock_retries:
                    log_json(logger, logging.WARNING, "catalog_sync_lock_held_gave_up", retries=retries - 1)
                    return
                # Requests while waiting to retry are covered by the retry itself.
                state.follow_up = False
                await self._sleep(self._retry_seconds)
                continue
            if getattr(outcome, "exit_code", 0) != 0:
                log_json(logger, logging.WARNING, "catalog_sync_incomplete", exit_code=outcome.exit_code)
            return
