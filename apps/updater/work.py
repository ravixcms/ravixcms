"""Temporary folders for an uploaded update bundle (shared hosting). The bundle is untrusted: only flat files with plain names are unpacked,
with count and size limits; everything is then verified (SHA-256, signature) by the normal update pipeline."""
import logging
import os
import re
import shutil
import stat
import zipfile

from contextlib import ExitStack, contextmanager

from django.utils.translation import gettext

from apps.core.managed_fs import directory, entry_info

from .errors import UpdateError

NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,100}$")
ALLOWED = re.compile(r"^(index\.json|index\.json\.sig|ravix-(core|theme|plugin)-[A-Za-z0-9._-]+\.zip)$")
MAX_FILES = 12


def new_folder(prefix: str = "upload"):
    from . import pipeline

    return pipeline._work_dir()


@contextmanager
def uploaded_bundle_folder():
    """Clean up only the directory belonging to this upload."""
    folder = new_folder()
    with ExitStack() as stack:
        try:
            parent_fd = stack.enter_context(directory(folder.parent))
            folder_fd = stack.enter_context(directory(folder))
            identity = os.fstat(folder_fd)
            if not os.path.samestat(identity, entry_info(parent_fd, folder.name)):
                raise UpdateError(gettext("Invalid update bundle member."))
        except OSError as exc:
            raise UpdateError(gettext("Invalid update bundle member.")) from exc
        try:
            yield folder
        finally:
            try:
                if (shutil.rmtree.avoids_symlink_attacks
                        and os.path.samestat(identity, entry_info(parent_fd, folder.name))):
                    shutil.rmtree(folder.name, dir_fd=parent_fd)
            except OSError:
                logging.getLogger(__name__).warning("Could not safely remove uploaded update work directory")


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
        invalid = gettext("Invalid update bundle member.")
        try:
            directory_fd = stack.enter_context(directory(folder))
        except OSError as exc:
            raise UpdateError(invalid) from exc
        directory_info = os.fstat(directory_fd)

        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        written = 0
        for info in infos:
            with zf.open(info) as src, os.fdopen(os.open(info.filename, flags, 0o600, dir_fd=directory_fd), "wb") as out:
                while chunk := src.read(1 << 20):
                    written += len(chunk)
                    if written > max_total:
                        raise UpdateError(gettext("The package is larger than the size limit."))
                    out.write(chunk)
        try:
            with directory(folder) as published_fd:
                published_info = os.fstat(published_fd)
        except OSError as exc:
            raise UpdateError(invalid) from exc
        if not os.path.samestat(directory_info, published_info):
            raise UpdateError(invalid)
