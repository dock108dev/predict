"""Read bounded pages from the archive's POSIX directory stream."""

import ctypes
import errno
import os
import struct
import sys
import sysconfig


PAGE_BYTES = 1024
PAGES_PER_TURN = 8
_DARWIN_HEADER = struct.Struct('=QQHHB')
_LINUX_HEADER = struct.Struct('=QqHB')
_LIBC = ctypes.CDLL(None, use_errno=True)
_MUSL = (sysconfig.get_config_var('HOST_GNU_TYPE') or '').endswith('-linux-musl')
if sys.platform == 'darwin':
    _READ = _LIBC.__getdirentries64
    _READ.argtypes = (ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_int64))
elif sys.platform == 'linux':
    # musl aliases getdents64 to getdents, which returns int. Both use
    # the Linux 64-bit record layout and the same directory cookies.
    _READ = _LIBC.getdents if _MUSL else _LIBC.getdents64
    _READ.argtypes = (ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t)
else:
    _READ = None
if _READ is not None:
    _READ.restype = ctypes.c_int if _MUSL else ctypes.c_ssize_t


def _directory_names(data):
    header = _DARWIN_HEADER if sys.platform == 'darwin' else _LINUX_HEADER
    index = 0
    while index < len(data):
        _, _, record_size, *_ = header.unpack_from(data, index)
        end = index + record_size
        if record_size <= header.size or end > len(data):
            raise OSError(errno.EIO, 'Invalid odds archive directory record')
        name = os.fsdecode(data[index + header.size:end].split(b'\0', 1)[0])
        index = end
        if name not in ('.', '..'):
            yield name


def read_page(directory, offset, identity):
    """Get the next page and its opaque resume cookie. An empty page marks EOF."""
    if _READ is None:
        raise OSError(errno.ENOSYS, 'Odds archive pagination requires Linux or macOS')
    fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        key = [info.st_dev, info.st_ino]
        position = offset if key == identity else 0
        os.lseek(fd, position, os.SEEK_SET)
        buffer = ctypes.create_string_buffer(PAGE_BYTES)
        if sys.platform == 'darwin':
            base = ctypes.c_int64()
            size = _READ(fd, buffer, PAGE_BYTES, ctypes.byref(base))
        else:
            size = _READ(fd, buffer, PAGE_BYTES)
        if size < 0:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code), directory)
        next_position = os.lseek(fd, 0, os.SEEK_CUR)
        if size and next_position == position:
            raise OSError(errno.EIO, 'Odds archive directory cursor did not advance', directory)
        return list(_directory_names(buffer.raw[:size])), next_position, key, size == 0
    finally:
        os.close(fd)
