"""Descriptor-based access to updater directories on supported POSIX hosts."""
import os
import stat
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


def entry_info(fd, name):
    return os.stat(name, dir_fd=fd, follow_symlinks=False)
