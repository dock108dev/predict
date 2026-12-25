"""Ordered collector cleanup. A timeout is never a confirmation of release."""
import asyncio
import inspect
import logging

from app.diagnostics import failure
from .current_policy import DEFAULT


async def cancel_and_join(*tasks):
    """Cancel the whole group before joining, leaving caller cancellation visible."""
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


class Cleanup:
    """Keep unfinished closes joinable on retry, even after caller cancellation."""

    def __init__(self, logger):
        self.logger = logger
        self.pending = {}
        self.completed = set()
        self.last = 'dispatch_revoked'
        self.errors = []

    def record(self, name, error):
        failure(self.logger, name, error)
        self.errors.append(error)

    async def attempt(self, name, action, *, timeout=DEFAULT['cleanup_seconds'], remember=True):
        if name in self.completed:
            return True
        if name not in self.pending:
            async def run():
                try:
                    result = action()
                    if inspect.isawaitable(result):
                        await result
                except (Exception, asyncio.CancelledError) as exc:
                    # A detached close must never leak provider text on loop exit.
                    return exc
            self.pending[name] = asyncio.create_task(run(), name=name)

        task = self.pending[name]
        loop = asyncio.get_running_loop()
        until = loop.time() + timeout if timeout is not None else None
        while not task.done():
            try:
                left = None if until is None else max(0, until - loop.time())
                _, pending = await asyncio.wait({task}, timeout=left)
                if pending:
                    self.record(name, TimeoutError())
                    return False
            except asyncio.CancelledError as exc:
                # wait() does not cancel the resource owner. Finish the bounded
                # join before continuing to any dependent step.
                self.record(name, exc)
        del self.pending[name]
        error = asyncio.CancelledError() if task.cancelled() else task.result()
        if error is not None:
            self.record(name, error)
            return False
        if remember:
            self.completed.add(name)
        self.last = name
        return True

    def finish(self):
        if not self.errors:
            return
        errors, self.errors = self.errors, []
        logging.getLogger(self.logger).error(
            'collector_cleanup_incomplete last_completed=%s pending=%s failures=%d',
            self.last, sorted(self.pending), len(errors))
        first = errors[0]
        if not isinstance(first, asyncio.CancelledError):
            for error in errors[1:]:
                if isinstance(error, asyncio.CancelledError):
                    raise error from first
        raise first
