"""Temporary folders for an uploaded update bundle (shared hosting). The bundle is untrusted: only flat files with plain names are unpacked,
with count and size limits; everything is then verified (SHA-256, signature) by the normal update pipeline."""
import os
import re
import stat
import zipfile

from contextlib import ExitStack

from django.utils.translation import gettext

from .errors import UpdateError

NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,100}$")
ALLOWED = re.compile(r"^(index\.json|index\.json\.sig|ravix-(core|theme|plugin)-[A-Za-z0-9._-]+\.zip)$")
MAX_FILES = 12


def new_folder(prefix: str = "upload"):
    from . import pipeline

    return pipeline._work_dir()


def extract_bundle(fileobj, folder, *, max_total: int) -> None:
    with zipfile.ZipFile(fileobj) as zf, ExitStack() as stack:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if not infos or len(infos) > MAX_FILES:
            raise UpdateError(gettext("This ZIP is not an update bundle (it must contain index.json and the package files)."))
        if sum(i.file_size for i in infos) > max_total:
            raise UpdateError(gettext("The package is larger than the size limit."))
        names = set()
        for info in infos:
            name = info.filename
            if "/" in name or "\\" in name or not NAME.fullmatch(name) or not ALLOWED.fullmatch(name):
                raise UpdateError(gettext("This ZIP is not an update bundle (it must contain index.json and the package files)."))
            mode = stat.S_IFMT(info.external_attr >> 16)
            if mode not in (0, stat.S_IFREG) or info.flag_bits & 0x1:
                raise UpdateError(gettext("Invalid update bundle member."))
            key = name.casefold()
            if key in names:
                raise UpdateError(gettext("Duplicate file name in update bundle."))
            names.add(key)
        if "index.json" not in names:
            raise UpdateError(gettext("index.json was not found in the update source folder."))
        directory_fd = None
        nofollow = getattr(os, "O_NOFOLLOW", 0)
        if os.open in os.supports_dir_fd and hasattr(os, "O_DIRECTORY") and nofollow:
            directory_fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | nofollow)
            stack.callback(os.close, directory_fd)

        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow | getattr(os, "O_BINARY", 0)
        written = 0
        for info in infos:
            target = info.filename if directory_fd is not None else folder / info.filename
            with zf.open(info) as src, os.fdopen(os.open(target, flags, 0o600, dir_fd=directory_fd), "wb") as out:
                while chunk := src.read(1 << 20):
                    written += len(chunk)
                    if written > max_total:
                        raise UpdateError(gettext("The package is larger than the size limit."))
                    out.write(chunk)
        if directory_fd is not None and not os.path.samestat(os.fstat(directory_fd), folder.lstat()):
            raise UpdateError(gettext("Invalid update bundle member."))
