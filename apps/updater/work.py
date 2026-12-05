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
        nofollow = getattr(os, "O_NOFOLLOW", 0)
        invalid = gettext("Invalid update bundle member.")
        if not (hasattr(os, "geteuid") and os.open in os.supports_dir_fd
                and hasattr(os, "O_DIRECTORY") and nofollow):
            raise UpdateError(invalid)
        try:
            directory_fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | nofollow)
        except OSError as exc:
            raise UpdateError(invalid) from exc
        stack.callback(os.close, directory_fd)
        directory_info = os.fstat(directory_fd)
        if directory_info.st_uid != os.geteuid() or directory_info.st_mode & 0o022:
            raise UpdateError(invalid)

        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow
        written = 0
        for info in infos:
            with zf.open(info) as src, os.fdopen(os.open(info.filename, flags, 0o600, dir_fd=directory_fd), "wb") as out:
                while chunk := src.read(1 << 20):
                    written += len(chunk)
                    if written > max_total:
                        raise UpdateError(gettext("The package is larger than the size limit."))
                    out.write(chunk)
        try:
            published_info = folder.lstat()
        except OSError as exc:
            raise UpdateError(invalid) from exc
        if not os.path.samestat(directory_info, published_info):
            raise UpdateError(invalid)
