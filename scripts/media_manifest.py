"""Scan a media tree with the Python standard library on either host."""

import hashlib
import json
import os
import stat
import sys
from pathlib import Path


def file_signature(file_stat):
    return (
        file_stat.st_dev,
        file_stat.st_ino,
        file_stat.st_size,
        file_stat.st_mtime_ns,
        file_stat.st_ctime_ns,
    )


def record_file(path):
    # The directory walk alone cannot detect a file replaced during the scan.
    listed = path.lstat()
    if not stat.S_ISREG(listed.st_mode):
        raise ValueError("The media tree contains a link or another unsupported entry.")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as source:
        before = os.fstat(source.fileno())
        if file_signature(listed) != file_signature(before):
            raise ValueError("A media file changed during verification.")
        digest = hashlib.file_digest(source, "sha256").hexdigest()
        after = path.lstat()
        if file_signature(before) != file_signature(after):
            raise ValueError("A media file changed during verification.")
    return [before.st_size, digest]


def raise_walk_error(error):
    raise error


def scan_media(root):
    root = Path(root)
    if not stat.S_ISDIR(root.lstat().st_mode):
        raise ValueError("The media root must be a directory and cannot be a symlink.")
    files = {}
    directories = []
    for directory, directory_names, filenames in os.walk(
        root, onerror=raise_walk_error
    ):
        directory = Path(directory)
        for name in directory_names:
            child = directory / name
            if not stat.S_ISDIR(child.lstat().st_mode):
                raise ValueError("The media tree contains a symlink.")
            directories.append(child.relative_to(root).as_posix())
        for name in filenames:
            child = directory / name
            files[child.relative_to(root).as_posix()] = record_file(child)
    return {"directories": sorted(directories), "files": files}


if __name__ == "__main__":
    try:
        json.dump(scan_media(sys.argv[1]), sys.stdout)
    except (OSError, ValueError):
        sys.exit(
            "Could not verify the media tree. Check for unreadable or changing "
            "files and symlinks."
        )
