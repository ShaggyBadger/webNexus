"""Validate the server-side location of private release artifacts."""

import os
import stat


def require_private_file(path):
    details = path.lstat()
    if (
        not stat.S_ISREG(details.st_mode)
        or details.st_uid != os.geteuid()
        or details.st_mode & 0o077
    ):
        raise ValueError("Snapshot inputs require private, user-owned files")


def require_private_output(path):
    parent = path.parent.lstat()
    if (
        not stat.S_ISDIR(parent.st_mode)
        or parent.st_uid != os.geteuid()
        or parent.st_mode & 0o077
    ):
        raise ValueError("Snapshot outputs require a private, user-owned directory")
    if path.exists() or path.is_symlink():
        raise ValueError("Snapshot output already exists")
