"""Versioned, restart-safe first views. Reading a view never runs its builder."""

from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import stat
from time import monotonic
from uuid import uuid4

from aiohttp import web

from app.storage.store import ROOT, stamp
from .local_security import HEADERS


VIEW_TTL = {'dashboard': 150, 'experiments': 35, 'market-history': 180}
HISTORY = 3
MAX_FRAME_BYTES = 4 * 1024 * 1024
MAX_INDEX_BYTES = 4096
FORMAT = 1
VERSION = re.compile(r'[0-9a-f]{32}')


def prepared_root():
    return Path(os.environ.get('PREDICT_PREPARED_VIEWS', ROOT / '.local/prepared-views'))


def utc():
    return datetime.now(timezone.utc)


def _atomic(path, body):
    pending = path.with_suffix('.tmp')
    try:
        with open(pending, 'wb', opener=_private_open) as stream:
            stream.write(body)
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


def _private_open(path, flags):
    return os.open(path, flags | os.O_NOFOLLOW, 0o600)


def _encoded(value):
    return json.dumps(value, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode()


def _read_json(path, limit):
    # Open without following symlinks. Nonblocking open also keeps a replaced
    # FIFO from blocking the reader before the regular-file check runs.
    with open(path, 'rb', opener=_read_flags) as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError('Prepared views require regular files')
        body = stream.read(limit + 1)
    if len(body) > limit:
        raise ValueError('Prepared view exceeds its read capacity')
    return json.loads(body)


def _read_flags(path, flags):
    return _private_open(path, flags | os.O_NONBLOCK)


class PreparedViews:
    def __init__(self, root=None):
        self.root = Path(root) if root is not None else prepared_root()
        self._frames = {}

    def producer_lock(self, name=None):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if name is not None:
            self._index_path(name)
        lock = open(self.root / ('producer.lock' if name is None else f'{name}.lock'), 'ab', opener=_private_open)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BaseException:
            lock.close()
            raise
        return lock

    def _index_path(self, name):
        VIEW_TTL[name]
        return self.root / f'{name}.json'

    def _index(self, name):
        try:
            value = _read_json(self._index_path(name), MAX_INDEX_BYTES)
            if (value['format'] == FORMAT and value['status'] in ('ready', 'failed')
                    and isinstance(value['versions'], list) and len(value['versions']) <= HISTORY
                    and all(VERSION.fullmatch(v) for v in value['versions'])):
                stamp(value['checked_at'])
                return value
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return {'format': FORMAT, 'versions': [], 'status': 'preparing'}

    def _frame_path(self, name, version):
        if name not in VIEW_TTL or not VERSION.fullmatch(version):
            raise ValueError('Invalid prepared view identity')
        return self.root / f'{name}-{version}.json'

    def publish(self, name, packet, *, failed=False, at=None):
        """Publish a complete build, acknowledge no change, or keep the last good build."""
        at = at or utc()
        index = self._index(name)
        versions = index['versions']
        size = 0
        published = None
        if packet is not None:
            worktable_version = packet.get('snapshot_version') if packet.get('worktable') else None
            version = worktable_version or uuid4().hex
            if not VERSION.fullmatch(version):
                raise ValueError('Invalid prepared view identity')
            built_at = packet.get('snapshot_built_at') or packet.get('read_at') or at.isoformat()
            stamp(built_at)
            body = _encoded({**packet, 'snapshot_built_at': built_at, 'snapshot_version': version})
            size = len(body)
            if size > MAX_FRAME_BYTES:
                raise ValueError('Prepared view exceeds its publication capacity')
            published = self._frame_path(name, version)
            _atomic(published, body)
            versions = [version, *versions[:HISTORY - 1]]
        index = {'format': FORMAT, 'versions': versions, 'checked_at': at.isoformat(),
                 'status': 'failed' if failed else 'ready'}
        try:
            _atomic(self._index_path(name), _encoded(index))
        except OSError:
            if published is not None:
                published.unlink(missing_ok=True)
            raise
        # Also remove a completed file left behind by an interrupted index write.
        if packet is not None:
            for path in self.root.glob(f'{name}-*.json'):
                if path.stem.removeprefix(name + '-') not in versions:
                    path.unlink(missing_ok=True)
        return size

    def frame(self, name, version=None, *, at=None):
        return self._frame(name, version, at or utc(), retry=True)

    def _frame(self, name, version, at, *, retry):
        index = self._index(name)
        versions = index['versions']
        # The request token selects an entry. Only validated index entries name files.
        selected = next((stored for stored in versions if version is None or stored == version), None)
        if selected is None:
            if version is not None:
                return {'snapshot_state': 'expired', 'reason': 'prepared_view_expired'}
            state = 'unavailable' if index['status'] == 'failed' else 'preparing'
            return {'snapshot_state': state, 'reason': 'prepared_view_' + state}

        frames = self._frames.setdefault(name, {})
        for old in frames.keys() - set(versions):
            del frames[old]
        if selected not in frames:
            try:
                packet = _read_json(self._frame_path(name, selected), MAX_FRAME_BYTES)
                if packet['snapshot_version'] != selected:
                    raise ValueError('Prepared view identity changed')
                frames[selected] = packet
            except (OSError, ValueError, KeyError, TypeError):
                if retry and version is None and self._index(name)['versions'][:1] != versions[:1]:
                    return self._frame(name, version, at, retry=False)
                state = 'unavailable' if version is None else 'expired'
                return {'snapshot_state': state, 'reason': 'prepared_view_' + state}

        valid_until = stamp(index['checked_at']) + timedelta(seconds=VIEW_TTL[name])
        state = 'ready' if index['status'] == 'ready' and at < valid_until else 'delayed'
        return {**frames[selected], 'snapshot_state': state, 'snapshot_valid_until': valid_until.isoformat(),
                'served_at': at.isoformat()}

    def response(self, name, known_version=None):
        started = monotonic()
        packet = self.frame(name)
        version = packet.get('snapshot_version')
        headers = {**HEADERS}
        if version:
            headers['ETag'] = f'"{version}"'
        if version and known_version in (version, f'"{version}"') and packet['snapshot_state'] == 'ready':
            response = web.Response(status=304, headers=headers)
        else:
            response = web.Response(body=_encoded(packet), content_type='application/json', headers=headers)
        response.headers['Server-Timing'] = f'prepared;dur={(monotonic() - started) * 1000:.3f}'
        return response
