"""Read either lossless representation of an immutable v1 odds shard."""

import gzip
import json
import os
from pathlib import Path
import sys

from .odds_archive import VERSION, digest

GZIP_SUFFIX = '.jsonl.gz'
ZSTD_SUFFIX = '.jsonl.zst'
SHARD_ROWS = 12000
SHARD_BYTES = 6 * 1024 * 1024
# An export may put a single oversized staging row in its own shard. Above
# the nominal target, still bound how much one damaged archive can allocate.
MAX_RAW_BYTES = 32 * 1024 * 1024
ZSTD_FRAME_OVERHEAD = 256 * 1024


def _suffix(path):
    for suffix in (GZIP_SUFFIX, ZSTD_SUFFIX):
        if path.name.endswith(suffix):
            return suffix
    raise ValueError('odds_archive_shard_encoding')


def alternate_shard_path(path):
    path = Path(path)
    suffix = _suffix(path)
    other = ZSTD_SUFFIX if suffix == GZIP_SUFFIX else GZIP_SUFFIX
    return path.with_name(path.name.removesuffix(suffix) + other)


def shard_paths(directory):
    """List each shard once, favoring its gzip file while both copies exist."""
    directory = Path(directory)
    paths = {}
    # Read gzip names on both sides of the zstd scan. Forward conversion and
    # rollback each publish their replacement before unlisting the original.
    for suffix in (GZIP_SUFFIX, ZSTD_SUFFIX, GZIP_SUFFIX):
        for path in directory.glob('*' + suffix):
            if path.name.startswith('.'):
                continue
            identity = path.name.removesuffix(suffix)
            if suffix == GZIP_SUFFIX or identity not in paths:
                paths[identity] = path
    return [paths[identity] for identity in sorted(paths)]


def compress_zstd(raw):
    if sys.version_info >= (3, 14):
        from compression import zstd

        return zstd.compress(raw, level=6)
    import zstandard

    return zstandard.ZstdCompressor(level=6).compress(raw)


def _read_zstd(source, max_bytes):
    compressed_limit = max_bytes + ZSTD_FRAME_OVERHEAD
    compressed = source.read(compressed_limit + 1)
    if len(compressed) > compressed_limit:
        raise ValueError('odds_archive_shard_size')
    # A writer emits one frame with a declared size. Validate the frame
    # through its end, including on versions using the compatibility codec.
    if sys.version_info >= (3, 14):
        from compression import zstd

        try:
            size = zstd.get_frame_info(compressed).decompressed_size
            if size is None:
                raise ValueError('odds_archive_zstd_frame')
            if size > max_bytes:
                raise ValueError('odds_archive_shard_size')
            decoder = zstd.ZstdDecompressor()
            raw = decoder.decompress(compressed, max_length=max_bytes + 1)
        except zstd.ZstdError as error:
            raise ValueError('odds_archive_zstd_frame') from error
        if not decoder.eof or decoder.unused_data or len(raw) != size:
            raise ValueError('odds_archive_zstd_frame')
        return raw
    import zstandard

    try:
        size = zstandard.frame_content_size(compressed)
        if size < 0:
            raise ValueError('odds_archive_zstd_frame')
        if size > max_bytes:
            raise ValueError('odds_archive_shard_size')
        return zstandard.ZstdDecompressor().decompress(compressed, allow_extra_data=False)
    except zstandard.ZstdError as error:
        raise ValueError('odds_archive_zstd_frame') from error


def _read_raw_exact(path, max_bytes):
    suffix = _suffix(path)
    with path.open('rb') as source:
        compressed_bytes = os.fstat(source.fileno()).st_size
        if suffix == GZIP_SUFFIX:
            with gzip.GzipFile(fileobj=source) as archive:
                raw = archive.read(max_bytes + 1)
        else:
            raw = _read_zstd(source, max_bytes)
    if len(raw) > max_bytes:
        raise ValueError('odds_archive_shard_size')
    return raw, compressed_bytes


def read_raw_exact(path, max_bytes=MAX_RAW_BYTES):
    """Read only the named representation, for example during recompression."""
    raw, _ = _read_raw_exact(Path(path), max_bytes)
    return raw


def read_raw_with_path(path, max_bytes=MAX_RAW_BYTES):
    """Return the opened path, raw contents, and its on-disk compressed size."""
    path = Path(path)
    try:
        raw, compressed_bytes = _read_raw_exact(path, max_bytes)
    except FileNotFoundError:
        # The original may have been unlinked after enumeration. A published
        # sibling can replace it. A corrupt or unreadable file still fails.
        path = alternate_shard_path(path)
        raw, compressed_bytes = _read_raw_exact(path, max_bytes)
    return path, raw, compressed_bytes


def read_raw(path, max_bytes=MAX_RAW_BYTES):
    _, raw, _ = read_raw_with_path(path, max_bytes)
    return raw


def validate_shard(raw, path, feed, day):
    path = Path(path)
    rows = [json.loads(line) for line in raw.splitlines()]
    if not rows or len(rows) > SHARD_ROWS:
        raise ValueError('odds_archive_shard_identity')
    for row in rows:
        if not isinstance(row, list) or len(row) != 9:
            raise ValueError('odds_archive_change_identity')
        identity, *body = row
        if body[0] != VERSION or identity != digest(body):
            raise ValueError('odds_archive_change_identity')
    ids = sorted(row[0] for row in rows)
    if (len(ids) != len(set(ids))
            or path.name.removesuffix(_suffix(path)) != digest([feed, day, ids])):
        raise ValueError('odds_archive_shard_identity')
    return rows


def load_shard(path, feed, day):
    path, raw, compressed_bytes = read_raw_with_path(path)
    return path, validate_shard(raw, path, feed, day), compressed_bytes


def read_shard(path, feed, day):
    """Keep the row-only API used by existing archive consumers."""
    _, rows, _ = load_shard(path, feed, day)
    return rows
