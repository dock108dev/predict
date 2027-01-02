"""Private, immutable R2 transfers for the Predict host."""

import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import stat
import subprocess
import tempfile
from time import monotonic
from urllib.parse import urlencode
from xml.etree import ElementTree


TRANSFER_TIMEOUT = 1800
CONTROL_TIMEOUT = 30
MAX_OBJECT_BYTES = 4 * 1024**3
CHUNK_BYTES = 1024**2
ACCOUNT_ENDPOINT = re.compile(r'https://[0-9a-f]{32}(?:\.eu)?\.r2\.cloudflarestorage\.com/?')
BUCKET_NAME = re.compile(r'[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]')
KEY_PART = re.compile(r'[A-Za-z0-9._-]+')
SHA256 = re.compile(r'[0-9a-f]{64}')


class R2StorageError(RuntimeError):
    """A transfer or verification failed with a credential-free diagnostic."""


def _credentials(settings):
    try:
        with Path(settings).open('rb') as file:
            raw = file.read(16 * 1024 + 1)
        if len(raw) > 16 * 1024:
            raise ValueError
        value = json.loads(raw)
        fields = {'access_key_id', 'secret_access_key', 'bucket', 'endpoint'}
        if not isinstance(value, dict) or set(value) != fields or not all(
            isinstance(value[key], str) for key in fields
        ):
            raise ValueError
        if (not re.fullmatch(r'[A-Za-z0-9._-]{1,256}', value['access_key_id'])
                or not re.fullmatch(r'[A-Za-z0-9_+/.=-]{1,256}', value['secret_access_key'])
                or not BUCKET_NAME.fullmatch(value['bucket'])
                or not ACCOUNT_ENDPOINT.fullmatch(value['endpoint'])):
            raise ValueError
    except (OSError, UnicodeError, ValueError):
        raise R2StorageError('R2 credentials could not be read or validated') from None
    return value


def _key(path):
    if (not isinstance(path, str) or not 1 <= len(path) <= 1024
            or any(part in ('.', '..') or not KEY_PART.fullmatch(part) for part in path.split('/'))):
        raise R2StorageError('R2 object key must be a canonical relative path')
    return path


def _receipt(key, sha256, size):
    return {'key': key, 'sha256': sha256, 'bytes': size}


def _status(code, returncode, action, *, accepted):
    if code not in accepted:
        if re.fullmatch(rb'[1-5][0-9]{2}', code):
            raise R2StorageError(f'R2 {action} returned HTTP {int(code)}')
        raise R2StorageError(f'R2 {action} failed before a valid HTTP response (curl exit {returncode})')
    if returncode:
        raise R2StorageError(f'R2 {action} transfer failed (curl exit {returncode})')


def _head_headers(raw, code):
    normalized = raw.replace(b'\r\n', b'\n')
    if not normalized.endswith(b'\n\n'):
        raise R2StorageError('R2 HEAD did not return complete response headers')
    final = normalized[:-2].rsplit(b'\n\n', 1)[-1]
    status_line, *header_lines = final.split(b'\n')
    if not re.fullmatch(rb'HTTP/(?:1\.[01]|[23]) ' + code + rb'(?: [^\r\n]*)?', status_line):
        raise R2StorageError('R2 HEAD response status did not match its headers')
    headers = []
    for line in header_lines:
        name, separator, value = line.partition(b':')
        if not separator or not re.fullmatch(rb"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name):
            raise R2StorageError('R2 HEAD returned a malformed response header')
        headers.append((name.lower(), value.strip(b' \t')))
    return headers


def backup_parts(key, size):
    """Keep the original key for part zero. The sidecar covers the whole ciphertext."""
    if size > MAX_OBJECT_BYTES and not (key.startswith('databases/') and key.endswith('.dump.cms')):
        raise R2StorageError('Only encrypted database backups support multiple objects')
    if size < 0 or size > 64_000_000_000:
        raise R2StorageError('Backup exceeds the maximum allocation')
    yield key, min(size, MAX_OBJECT_BYTES)
    for offset in range(MAX_OBJECT_BYTES, size, MAX_OBJECT_BYTES):
        yield f'{key}.part-{offset // MAX_OBJECT_BYTES:04d}', min(size - offset, MAX_OBJECT_BYTES)


class _BackupStream:
    def __init__(self, output):
        self.output = output
        self.digest = hashlib.sha256()

    def write(self, chunk):
        self.digest.update(chunk)
        if self.output is not None:
            self.output.write(chunk)


def _fingerprint(file, limit=MAX_OBJECT_BYTES):
    details = os.fstat(file.fileno())
    if not stat.S_ISREG(details.st_mode) or not 0 <= details.st_size <= limit:
        raise R2StorageError('R2 upload requires a regular file within the single-object size limit')
    size_and_mtime = (details.st_size, details.st_mtime_ns)
    digest = hashlib.file_digest(file, 'sha256').hexdigest()
    _check_source(file, size_and_mtime)
    file.seek(0)
    return digest, size_and_mtime


def _check_source(file, expected):
    details = os.fstat(file.fileno())
    if (details.st_size, details.st_mtime_ns) != expected:
        raise R2StorageError('Local R2 upload source changed during the transfer')


class R2Storage:
    """Upload exact files or restore them by their expected content digest."""

    def __init__(self, settings: Path):
        value = _credentials(settings)
        self._base = f"{value['endpoint'].rstrip('/')}/{value['bucket']}"
        self._config = (
            f'user = "{value["access_key_id"]}:{value["secret_access_key"]}"\n'
            'aws-sigv4 = "aws:amz:auto:s3"\n'
        ).encode('ascii')

    def _curl(self, key, *options, timeout=None):
        return [
            'curl', '--disable', '--config', '-', '--silent', '--proto', '=https',
            '--noproxy', '*', '--connect-timeout', '15', '--max-time',
            str(TRANSFER_TIMEOUT if timeout is None else timeout),
            '--speed-limit', '4096', '--speed-time', '60', *options, '--url', f'{self._base}/{key}',
        ]

    def _control(self, key, action, *options):
        command = self._curl(key, *options, '--output', os.devnull, '--write-out', '%{http_code}',
                             timeout=CONTROL_TIMEOUT)
        try:
            return subprocess.run(command, input=self._config, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  timeout=CONTROL_TIMEOUT + 5, check=False)
        except subprocess.TimeoutExpired:
            raise R2StorageError(f'R2 {action} timed out') from None
        except OSError:
            raise R2StorageError(f'R2 {action} could not start curl') from None

    def inventory(self) -> dict[str, int]:
        """List the private bucket. Never admit new spending from a partial page."""
        objects = {}
        params = {"list-type": 2}
        tokens = set()
        tags = {}
        while True:
            command = self._curl("", "--fail", "--max-filesize", str(2 * CHUNK_BYTES), timeout=CONTROL_TIMEOUT)
            command[-1] = self._base + "?" + urlencode(params)
            result = subprocess.run(command, input=self._config, capture_output=True, timeout=CONTROL_TIMEOUT + 5)
            if result.returncode:
                raise R2StorageError("R2 inventory failed")
            page = ElementTree.fromstring(result.stdout)
            entries = page.findall("{*}Contents")
            if page.findtext("{*}KeyCount") != str(len(entries)):
                raise R2StorageError("R2 inventory count mismatch")
            for item in entries:
                name = _key(item.findtext("{*}Key"))
                size = int(item.findtext("{*}Size"))
                if size < 0 or name in objects:
                    raise R2StorageError("R2 inventory changed")
                objects[name] = size
                tag = item.findtext("{*}ETag")
                if tag and re.fullmatch(r'"[A-Za-z0-9._-]{1,128}"', tag):
                    tags[name] = tag
            truncated = page.findtext("{*}IsTruncated")
            token = page.findtext("{*}NextContinuationToken")
            if truncated == "false" and not token:
                self.inventory_etags = tags
                return objects
            if truncated != "true" or not token or token in tokens:
                raise R2StorageError("R2 inventory incomplete")
            tokens.add(token)
            params["continuation-token"] = token

    def object_size(self, key: str) -> int | None:
        """Return the exact remote object length, or None after a verified 404."""
        result = self._control(_key(key), 'HEAD', '--head', '--dump-header', '-')
        code = result.stdout[-3:]
        _status(code, result.returncode, 'HEAD', accepted={b'200', b'404'})
        headers = _head_headers(result.stdout[:-3], code)
        if code == b'404':
            return None
        lengths = [value for name, value in headers if name == b'content-length']
        if len(lengths) != 1 or not re.fullmatch(rb'[0-9]{1,20}', lengths[0]):
            raise R2StorageError('R2 HEAD did not return one valid Content-Length')
        return int(lengths[0])

    def delete(self, key: str) -> None:
        """Delete one exact key, accepting an already absent object."""
        result = self._control(_key(key), 'DELETE', '--request', 'DELETE')
        _status(result.stdout, result.returncode, 'DELETE', accepted={b'204', b'404'})

    def _put(self, key, file, sha256):
        descriptor = file.fileno()
        descriptor_path = (Path('/proc/self/fd') if Path('/proc/self/fd').is_dir() else Path('/dev/fd'))
        command = self._curl(
            key, '--upload-file', str(descriptor_path / str(descriptor)), '--output', os.devnull,
            '--header', 'If-None-Match: *', '--header', f'x-amz-content-sha256: {sha256}',
            '--write-out', '%{http_code}',
        )
        try:
            result = subprocess.run(command, input=self._config, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    pass_fds=(descriptor,), timeout=TRANSFER_TIMEOUT + 5, check=False)
        except subprocess.TimeoutExpired:
            raise R2StorageError('R2 PUT timed out') from None
        except OSError:
            raise R2StorageError('R2 PUT could not start curl') from None
        _status(result.stdout.strip(), result.returncode, 'PUT', accepted={b'200', b'201', b'204', b'412'})

    def _download(self, key, *, output=None, limit=MAX_OBJECT_BYTES, etag=None):
        command = self._curl(key, '--fail', '--max-filesize', str(limit), '--output', '-',
                             '--write-out', '%{stderr}%{http_code}')
        if etag is not None:
            if not re.fullmatch(r'"[A-Za-z0-9._-]{1,128}"', etag):
                raise R2StorageError("Invalid reference ETag")
            command.extend(("--header", f"If-Match: {etag}"))
        digest = hashlib.sha256()
        size = 0
        deadline = monotonic() + TRANSFER_TIMEOUT + 5
        try:
            with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE) as transfer:
                try:
                    transfer.stdin.write(self._config)
                    transfer.stdin.close()
                    with selectors.DefaultSelector() as selector:
                        selector.register(transfer.stdout, selectors.EVENT_READ)
                        while True:
                            if not selector.select(max(0, deadline - monotonic())):
                                raise R2StorageError('R2 GET timed out')
                            chunk = os.read(transfer.stdout.fileno(), CHUNK_BYTES)
                            if not chunk:
                                break
                            size += len(chunk)
                            if size > limit:
                                raise R2StorageError('R2 object exceeds expected size')
                            digest.update(chunk)
                            if output is not None:
                                output.write(chunk)
                    returncode = transfer.wait(timeout=max(0, deadline - monotonic()))
                    _status(transfer.stderr.read().strip(), returncode, 'GET', accepted={b'200'})
                finally:
                    if transfer.poll() is None:
                        transfer.kill()
        except subprocess.TimeoutExpired:
            raise R2StorageError('R2 GET timed out') from None
        except OSError:
            raise R2StorageError('R2 download could not be streamed') from None
        return digest.hexdigest(), size

    def _backup(self, key, file, size, source):
        """Retry each immutable part from the same sealed spool, including after a lost response."""
        if shutil.disk_usage(source.parent).free < MAX_OBJECT_BYTES + 6_000_000_000:
            raise R2StorageError('Insufficient backup staging space')
        for name, length in backup_parts(key, size):
            with tempfile.TemporaryFile(dir=source.parent) as part:
                remaining = length
                while remaining:
                    chunk = file.read(min(remaining, CHUNK_BYTES))
                    if not chunk:
                        raise R2StorageError('Truncated backup spool')
                    remaining -= part.write(chunk)
                part.seek(0)
                digest, _ = _fingerprint(part)
                self._put(name, part, digest)

    def _read_backup(self, key, expected_sha256, output=None, *, size=None):
        # Off-host clients can have just a trusted digest. Stop at the
        # matching complete digest or a short final segment. Never publish
        # partial content, even if a remote segment has the right length.
        stream = _BackupStream(output)
        total = 0
        for name, limit in backup_parts(key, size if size is not None else 64_000_000_000):
            _, length = self._download(name, output=stream, limit=limit)
            total += length
            if stream.digest.hexdigest() == expected_sha256 or length != MAX_OBJECT_BYTES:
                break
        return stream.digest.hexdigest(), total

    def put_verified(self, source: Path, key: str) -> dict:
        """Create or confirm an immutable object, then hash a full GET."""
        key = _key(key)
        try:
            descriptor = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(descriptor, 'rb') as file:
                size = os.fstat(file.fileno()).st_size
                segmented = size > MAX_OBJECT_BYTES
                if segmented:
                    list(backup_parts(key, size))
                sha256, source_identity = _fingerprint(file, size)
                if segmented:
                    self._backup(key, file, size, source)
                else:
                    self._put(key, file, sha256)
                _check_source(file, source_identity)
        except OSError:
            raise R2StorageError('Local R2 upload source could not be read') from None
        actual = (self._read_backup(key, sha256, size=size) if segmented
                  else self._download(key, limit=source_identity[0]))
        if actual != (sha256, source_identity[0]):
            raise R2StorageError('R2 object differs from the local source')
        return _receipt(key, sha256, actual[1])

    def verify_object(self, key: str, expected_sha256: str, expected_size: int, *, etag=None) -> None:
        """Hash the current object without making a local copy."""
        if expected_size > MAX_OBJECT_BYTES and etag is None:
            actual = self._read_backup(_key(key), expected_sha256, size=expected_size)
        else:
            actual = self._download(_key(key), limit=expected_size, etag=etag)
        if actual != (expected_sha256, expected_size):
            raise R2StorageError('R2 object does not match its verified SHA-256 and size')

    def get_verified(self, key: str, destination: Path, expected_sha256: str) -> dict:
        """Restore into a new file only after verifying the complete download."""
        key = _key(key)
        if not isinstance(expected_sha256, str) or not SHA256.fullmatch(expected_sha256):
            raise R2StorageError('R2 restore requires an expected SHA-256 digest')
        destination = Path(destination)
        try:
            with tempfile.NamedTemporaryFile(prefix='.predict-restore-', dir=destination.parent) as output:
                if key.startswith('databases/') and key.endswith('.dump.cms'):
                    sha256, size = self._read_backup(key, expected_sha256, output)
                else:
                    sha256, size = self._download(key, output=output)
                if sha256 != expected_sha256:
                    raise R2StorageError('R2 restore digest did not match')
                output.flush()
                os.fsync(output.fileno())
                os.link(output.name, destination)
            directory = os.open(destination.parent, os.O_DIRECTORY | os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        except FileExistsError:
            raise R2StorageError('R2 restore destination already exists') from None
        except OSError:
            raise R2StorageError('Verified R2 restore could not be published') from None
        return _receipt(key, sha256, size)
