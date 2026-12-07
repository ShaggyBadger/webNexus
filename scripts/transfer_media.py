#!/usr/bin/env python3
"""Pull uploads into staging without changing the active media directory."""

import argparse
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path, PurePosixPath

if __package__:
    from .media_manifest import scan_media
else:
    from media_manifest import scan_media


def relative_media_path(value):
    if (
        not isinstance(value, str)
        or any(part in {"", ".", ".."} for part in value.split("/"))
        or "\0" in value
        or "\\" in value
    ):
        raise ValueError("A database media path is not a safe relative path.")
    return value


def load_references(path):
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            entry = json.loads(line)
            if not isinstance(entry, dict):
                raise ValueError("A database media reference is invalid.")
            filename = relative_media_path(entry.get("path"))
            kind = entry.get("kind")
            status = entry.get("status")
            checksum = entry.get("sha256")
            if not isinstance(kind, str) or not isinstance(status, str):
                raise ValueError(
                    "A database media reference has an invalid type or status."
                )
            if checksum is not None and checksum != "":
                if not isinstance(checksum, str) or not re.fullmatch(
                    "[0-9a-fA-F]{64}", checksum
                ):
                    raise ValueError("A database media checksum is invalid.")
                checksum = checksum.lower()
            yield {
                "path": filename,
                "kind": kind,
                "status": status,
                "sha256": checksum or None,
            }


def ssh_options(control):
    return [
        "ssh",
        "-T",
        "-S",
        str(control),
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "ProxyCommand=false",
    ]


def source_manifest(ssh, target, source):
    scanner = Path(__file__).with_name("media_manifest.py").read_bytes()
    result = subprocess.run(
        [*ssh, "--", target, shlex.join(["python3", "-B", "-", str(source)])],
        input=scanner,
        capture_output=True,
        check=False,
    )
    if result.returncode:
        raise ValueError(
            "Could not verify the remote media tree. Check SSH and the source folder."
        )
    return json.loads(result.stdout)


def copy_media(ssh, target, source, destination):
    result = subprocess.run(
        [
            "rsync",
            "--recursive",
            "--times",
            "--perms",
            "--delete",
            "--checksum",
            "--no-links",
            "--secluded-args",
            "--chmod=Du+rwx,Dgo-rwx,Fu+rw,Fgo-rwx",
            "-e",
            shlex.join(ssh),
            "--",
            f"{target}:{source}/",
            f"{destination}/",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if result.returncode:
        raise ValueError(f"Media transfer failed (rsync exit {result.returncode}).")


def seed_media(source, destination):
    if not stat.S_ISDIR(source.lstat().st_mode):
        raise ValueError("The active media folder must be a directory.")
    if destination.exists():
        if not stat.S_ISDIR(destination.lstat().st_mode) or any(destination.iterdir()):
            raise ValueError("The staging media folder must be empty.")
    # Copy links as links so the seed never follows them. The scan will reject them.
    shutil.copytree(source, destination, dirs_exist_ok=True, symlinks=True)
    scan_media(destination)


def verify_references(references, source):
    missing = []
    for entry in references:
        filename = entry["path"]
        if filename in source["directories"]:
            raise ValueError("A database media reference points to a directory.")
        if filename not in source["files"]:
            missing.append(entry)
        elif entry["sha256"] and entry["sha256"] != source["files"][filename][1]:
            raise ValueError(
                "A source file does not match the checksum in its database record."
            )
    return missing


def write_report(path, manifest, missing):
    counts = Counter((entry["kind"], entry["status"]) for entry in missing)
    report = {
        "files": len(manifest["files"]),
        "bytes": sum(size for size, digest in manifest["files"].values()),
        "missing_source": missing,
        "missing_counts": [
            {"kind": kind, "status": status, "count": count}
            for (kind, status), count in sorted(counts.items())
        ],
    }
    descriptor, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(report, stream, indent=2)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    print(
        f"Verified {report['files']} media files. {len(missing)} source references are missing."
    )


def transfer(args):
    if not re.fullmatch(
        r"(?:[a-zA-Z0-9_.-]+@)?[a-zA-Z0-9_][a-zA-Z0-9_.-]*", args.ssh_target
    ):
        raise ValueError("Set a valid SSH host or user@host.")
    if (
        "\0" in args.remote_root
        or not args.remote_root.startswith("/")
        or ".." in args.remote_root.split("/")
    ):
        raise ValueError(
            "Set the remote checkout to an absolute path without parent references."
        )
    if args.destination.is_symlink() or args.source_media.is_symlink():
        raise ValueError("The active and staged media folders cannot be symlinks.")
    active = args.source_media.resolve()
    staged = args.destination.resolve()
    if active == staged or active in staged.parents or staged in active.parents:
        raise ValueError(
            "The staged media folder must be separate from the active media folder."
        )
    report = args.report.parent.resolve() / args.report.name
    if (
        report == active
        or active in report.parents
        or report == staged
        or staged in report.parents
    ):
        raise ValueError(
            "The media report must be outside the active and staged media folders."
        )
    references = list(load_references(args.references))
    source = PurePosixPath(args.remote_root) / "media"
    ssh = ssh_options(args.ssh_control)
    before = source_manifest(ssh, args.ssh_target, source)
    missing = verify_references(references, before)
    seed_media(active, staged)
    copy_media(ssh, args.ssh_target, source, staged)
    after = source_manifest(ssh, args.ssh_target, source)
    if before != after:
        raise ValueError(
            "Files changed on the server during the copy. Run the refresh again."
        )
    if scan_media(staged) != after:
        raise ValueError("The staged media does not match the files on the server.")
    write_report(report, after, missing)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ssh-target", required=True)
    parser.add_argument("--ssh-control", required=True, type=Path)
    parser.add_argument("--remote-root", required=True)
    parser.add_argument("--references", required=True, type=Path)
    parser.add_argument("--source-media", required=True, type=Path)
    parser.add_argument("--destination", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        transfer(args)
    except json.JSONDecodeError:
        sys.exit("Could not read the media manifest or database references.")
    except OSError:
        sys.exit(
            "Could not read or write the media copy. Check paths, permissions, and available space."
        )
    except ValueError as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
