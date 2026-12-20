"""Open regular job files inside the private volume without following links."""

import errno
import os
import re
import stat

from django.conf import settings


def job_component(path):
    root = settings.JOBS
    directory = path.parent
    if (directory.parent != root or not re.fullmatch(r"[a-f0-9]{32}", directory.name)
            or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", path.name)):
        raise FileNotFoundError("Fichier privé indisponible.")
    return root, directory


def open_file(path, *, writable=False):
    access = os.O_RDWR if writable else os.O_RDONLY
    root, directory = job_component(path)
    if os.name == "posix":
        dir_flags = os.O_DIRECTORY | os.O_NOFOLLOW
        try:
            root_fd = os.open(root, dir_flags)
            try:
                job_fd = os.open(directory.name, dir_flags, dir_fd=root_fd)
                try:
                    fd = os.open(path.name, access | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=job_fd)
                finally:
                    os.close(job_fd)
            finally:
                os.close(root_fd)
        except OSError as exc:
            if exc.errno not in (errno.ENOENT, errno.ELOOP, errno.ENOTDIR, errno.EACCES):
                raise
            raise FileNotFoundError("Fichier privé indisponible.") from None
    else:
        # Windows may supply the trusted temporary root as an 8.3 alias.
        # Canonicalize only that root. The job component must remain literal.
        if (root.is_symlink() or root.is_junction() or directory.is_symlink() or directory.is_junction()
                or path.is_symlink() or path.is_junction()
                or path.resolve(strict=True).parent != root.resolve(strict=True) / directory.name):
            raise FileNotFoundError("Fichier privé indisponible.")
        fd = os.open(path, access | os.O_BINARY)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise FileNotFoundError("Fichier privé indisponible.")
    return os.fdopen(fd, "r+b" if writable else "rb")


def size(path):
    with open_file(path) as stream:
        return os.fstat(stream.fileno()).st_size


def copy(path, target):
    from shutil import copyfileobj

    with open_file(path) as incoming:
        # Only immutable snapshots within the private volume, never original user files.
        if getattr(settings, "PORTABLE_FS", "") == "NTFS" and path.name == "source.bin":
            job_component(target)
            try:
                os.link(path, target)
                return
            except OSError:
                pass  # exFAT, ACL restrictions, or a volume without hard links
        with target.open("xb") as outgoing:
            copyfileobj(incoming, outgoing, length=1024**2)
