"""Versioned, restart-safe first views. Reading a view never runs its builder."""

from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import re
from time import monotonic
from uuid import uuid4

from aiohttp import web

from app.storage.store import ROOT, stamp
from .local_security import HEADERS


VIEW_TTL = {'dashboard': 150, 'experiments': 35, 'market-history': 180}
HISTORY = 3
MAX_FRAME_BYTES = 4 * 1024 * 1024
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


class PreparedViews:
    def __init__(self, root=None):
        self.root = Path(root) if root is not None else prepared_root()
        self._frames = {}

    def producer_lock(self):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock = open(self.root / 'producer.lock', 'ab', opener=_private_open)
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
            value = json.loads(self._index_path(name).read_bytes())
            if (value['format'] == FORMAT and value['status'] in ('ready', 'failed')
                    and isinstance(value['versions'], list) and len(value['versions']) <= HISTORY
                    and all(VERSION.fullmatch(v) for v in value['versions'])):
                stamp(value['checked_at'])
                return value
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return {'format': FORMAT, 'versions': [], 'status': 'preparing'}

    def _frame_path(self, name, version):
        return self.root / f'{name}-{version}.json'

    def publish(self, name, packet, *, failed=False, at=None):
        """Publish a complete build, acknowledge no change, or keep the last good build."""
        at = at or utc()
        index = self._index(name)
        versions = index['versions']
        size = 0
        published = None
        if packet is not None:
            version = uuid4().hex
            built_at = packet.get('read_at') or at.isoformat()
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
        at = at or utc()
        index = self._index(name)
        versions = index['versions']
        if version is not None and version not in versions:
            return {'snapshot_state': 'expired', 'reason': 'prepared_view_expired'}
        selected = version or next(iter(versions), None)
        if selected is None:
            state = 'unavailable' if index['status'] == 'failed' else 'preparing'
            return {'snapshot_state': state, 'reason': 'prepared_view_' + state}

        frames = self._frames.setdefault(name, {})
        for old in frames.keys() - set(versions):
            del frames[old]
        if selected not in frames:
            try:
                with self._frame_path(name, selected).open('rb') as stream:
                    body = stream.read(MAX_FRAME_BYTES + 1)
                if len(body) > MAX_FRAME_BYTES:
                    raise ValueError('Prepared view exceeds its read capacity')
                packet = json.loads(body)
                if packet['snapshot_version'] != selected:
                    raise ValueError('Prepared view identity changed')
                frames[selected] = packet
            except (OSError, ValueError, KeyError, TypeError):
                if version is None and self._index(name)['versions'][:1] != versions[:1]:
                    return self.frame(name, at=at)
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
