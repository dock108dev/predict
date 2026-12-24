"""Thread completion ownership shared by collection and dashboard callers."""
import asyncio
from contextvars import copy_context

from app.diagnostics import failure


async def joined_thread(logger, operation, fn, /, *args, **kwargs):
    """Join actual completion before propagating cancellation or releasing a slot.

    Diagnostic names belong to the caller; cancellation/error precedence lives
    here. This does not impose a deadline or undo a completed write.
    """
    def outcome():
        # A shielded future must not raise provider/storage exceptions: Python
        # can log their raw messages after its original waiter is cancelled.
        try:
            return fn(*args, **kwargs), None
        except BaseException as exc:
            return None, exc

    # asyncio.run cancels every Task during teardown, including a shielded
    # to_thread task. Keep the executor future itself so a cancelled caller
    # still joins the actual write. Match to_thread's context propagation.
    worker = asyncio.get_running_loop().run_in_executor(None, copy_context().run, outcome)
    cancelled = None
    while not worker.done():
        try:
            await asyncio.shield(worker)
        except asyncio.CancelledError as exc:
            cancelled = cancelled or exc
    value, error = worker.result()
    if cancelled is not None:
        if error is not None:
            failure(logger, operation, error)
        raise cancelled
    if error is not None:
        raise error
    return value
