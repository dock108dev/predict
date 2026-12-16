"""Saved owner rechecks, independent of the execution and research work queues."""

import asyncio
from hashlib import sha256
import os
from pathlib import Path

from app.research import execution_framework
from app.research.novig_paper_execution import PAPER_KEY_FILE, PAPER_KEY_ID
from .prepared_views import _atomic, _encoded, _read_json, prepared_root


def configured_key():
    try:
        key_id = os.environ[PAPER_KEY_ID]
        path = Path(os.environ[PAPER_KEY_FILE])
        info = path.stat()
    except (KeyError, OSError):
        return None
    identity = (key_id, str(path), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
    return sha256(_encoded(identity)).hexdigest()


class PaperConnectionSettings:
    def __init__(self):
        self.path = prepared_root() / 'paper-connection-check.json'
        self.pending = None

    def saved(self, fill_status, key=None):
        key = key or configured_key()
        if key:
            try:
                entry = _read_json(self.path, 4096)
                if entry['key'] == key:
                    return dict(fill_status, **entry['check'])
            except (OSError, ValueError, KeyError, TypeError):
                pass
        return fill_status

    async def recheck(self, read_status):
        if self.pending is None or self.pending.done():
            self.pending = asyncio.create_task(self._recheck(read_status))
        return await asyncio.shield(self.pending)

    async def _recheck(self, read_status):
        key = configured_key()
        status = await read_status()
        checked = await execution_framework.check_paper_connection(status)
        if key and key == configured_key() and 'checked_at' in checked:
            fields = ('state', 'checked_at', 'last_verified_at', 'check_reason')
            previous = self.saved(status, key)
            saved = {name: checked[name] for name in fields if name in checked}
            if previous.get('last_verified_at'):
                saved.setdefault('last_verified_at', previous['last_verified_at'])
            try:
                self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                _atomic(self.path, _encoded(dict(key=key, check=saved)))
            except OSError as error:
                from app.diagnostics import failure
                failure(__name__, 'paper_connection_check_save', error)
                checked['check_saved'] = False
            checked.update(saved)
        return checked

    async def cleanup(self, _app):
        if self.pending is not None and not self.pending.done():
            await asyncio.gather(self.pending, return_exceptions=True)
