"""PUB-093: size the event loop's default thread pool, which every ``asyncio.to_thread`` call uses."""

from __future__ import annotations

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor

from publisher_v2.utils.logging import log_json

_logger = logging.getLogger("publisher_v2.web.io_executor")


def install_io_executor(loop: asyncio.AbstractEventLoop, n: int) -> ThreadPoolExecutor:
    """Install an ``n``-thread ``pv2-io`` pool as ``loop``'s default executor and return it.

    An executor already installed (or lazily created) on the loop is shut down without waiting.
    """
    # CPython attribute: the public API offers no way to read the current default executor,
    # and replacing one without shutting it down would leak its threads.
    previous = getattr(loop, "_default_executor", None)
    if previous is not None:
        previous.shutdown(wait=False)
        log_json(_logger, logging.WARNING, "io_executor_replaced", threads=n)
    executor = ThreadPoolExecutor(max_workers=n, thread_name_prefix="pv2-io")
    loop.set_default_executor(executor)
    log_json(_logger, logging.INFO, "io_executor_installed", threads=n)
    return executor
