"""Descriptor-based access to updater directories on supported POSIX hosts."""
import ctypes
import errno
import os
import stat
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path


@contextmanager
def directory(path: Path, *, private=True):
    if (os.name != "posix" or not {os.open, os.stat} <= os.supports_dir_fd
            or not hasattr(os, "O_NONBLOCK") or not hasattr(os, "O_DIRECTORY") or not getattr(os, "O_NOFOLLOW", 0)):
        raise OSError("Secure directory descriptors are unavailable")
    anchor, *parts = path.absolute().parts
    if ".." in parts:
        raise OSError("Invalid directory path")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    uid = os.geteuid()
    with ExitStack() as stack:
        fd = os.open(anchor, flags)
        stack.callback(os.close, fd)
        if os.fstat(fd).st_mode & 0o022:
            raise OSError("Unsafe filesystem root")
        for index, part in enumerate(parts):
            fd = os.open(part, flags, dir_fd=fd)
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            terminal = private and index == len(parts) - 1
            owners = {uid} if terminal else {uid, 0}
            sticky_parent = not terminal and info.st_mode & stat.S_ISVTX
            if info.st_uid not in owners or (info.st_mode & 0o022 and not sticky_parent):
                raise OSError("Unsafe directory ownership or permissions")
        yield fd


def _component(name):
    if not isinstance(name, str) or not name or name in (".", "..") or any(c in name for c in "/\\\0"):
        raise OSError(errno.EINVAL, "Expected a single directory entry")
    return name


def entry_info(fd, name):
    return os.stat(_component(name), dir_fd=fd, follow_symlinks=False)


def rename_noreplace(source, destination, *, src_dir_fd, dst_dir_fd):
    """Move a single entry atomically, refusing every existing destination."""
    _rename_linux(source, destination, src_dir_fd, dst_dir_fd, 1)


def exchange_entries(source, destination, *, src_dir_fd, dst_dir_fd):
    """Atomically exchange two entries without an intermediate missing name."""
    _rename_linux(source, destination, src_dir_fd, dst_dir_fd, 2)


def _rename_linux(source, destination, src_dir_fd, dst_dir_fd, flags):
    source = os.fsencode(_component(source))
    destination = os.fsencode(_component(destination))
    if sys.platform != "linux":
        raise OSError(errno.ENOTSUP, "Atomic no-replace rename is unavailable")
    try:
        rename = ctypes.CDLL(None, use_errno=True).renameat2
    except AttributeError as exc:
        raise OSError(errno.ENOTSUP, "Atomic no-replace rename is unavailable") from exc
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(src_dir_fd, source, dst_dir_fd, destination, flags):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
