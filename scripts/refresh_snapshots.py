"""Refresh or roll back a laptop-only database and media copy."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from uuid import uuid4


ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / ".webnexus-local"
COPIES = STATE / "copies"
REPORTS = STATE / "reports"
SELECTION = STATE / "active.env"
JOURNAL = STATE / "activation.json"
COPY_ID = re.compile(r"(?:initial|[0-9]{14}_[a-f0-9]{8})")
SSH_OPTIONS = ["-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=10"]
DEPLOYED_IMAGES = (
    "homepage/images/josh.jpg",
    "images/solidEagleColor.jpeg",
    "images/swtoEagle.png",
)
HEALTH_CHECK = """
import json, os, sys
from urllib.request import urlopen
assert os.environ["WEBNEXUS_DB_NAME"] == sys.argv[1]
assert os.environ["WEBNEXUS_MEDIA_ROOT"] == sys.argv[2]
with urlopen("http://127.0.0.1:8000/system/health/", timeout=2) as response:
    assert json.load(response)["db_status"] == "DB_READY"
"""


class RefreshError(Exception):
    pass


def run(command, **kwargs):
    return subprocess.run(command, check=True, cwd=ROOT, **kwargs)


def compose(*args, **kwargs):
    return run(["docker", "compose", *args], **kwargs)


def require_local_docker():
    endpoint = os.environ.get("DOCKER_HOST")
    if not endpoint or os.environ.get("DOCKER_CONTEXT"):
        endpoint = run(
            ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
            capture_output=True,
            text=True,
        ).stdout.strip()
    if not endpoint.startswith("unix:///"):
        raise RefreshError("Select a local Docker context before refreshing.")


def atomic_write(path, contents):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as temp:
        try:
            temp.write(contents)
            temp.flush()
            os.fsync(temp.fileno())
            os.replace(temp.name, path)
        finally:
            Path(temp.name).unlink(missing_ok=True)


def require_copy_id(value):
    if not isinstance(value, str) or not COPY_ID.fullmatch(value):
        raise RefreshError("Invalid local copy ID.")
    return value


def database_name(copy_id):
    return f"webnexus_{require_copy_id(copy_id)}"


def media_root(copy_id):
    return f"/app/.webnexus-local/copies/{require_copy_id(copy_id)}/media"


def media_path(copy_id):
    path = COPIES / require_copy_id(copy_id) / "media"
    if not path.is_dir() or path.resolve() != path:
        raise RefreshError(
            "The selected local media directory is unavailable or unsafe."
        )
    return path


def selection():
    values = {}
    for line in SELECTION.read_text().splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            key, sep, value = line.partition("=")
            if not sep:
                raise RefreshError("Invalid local copy settings.")
            values[key] = value.strip()
    name = values.get("WEBNEXUS_DB_NAME", "")
    current = require_copy_id(name.removeprefix("webnexus_"))
    if name != database_name(current) or values.get(
        "WEBNEXUS_MEDIA_ROOT"
    ) != media_root(current):
        raise RefreshError("The local database and media settings do not match.")
    previous = values.get("WEBNEXUS_PREVIOUS_COPY_ID", "")
    if previous:
        require_copy_id(previous)
        if previous == current:
            raise RefreshError("The current and preceding copy are identical.")
    media_path(current)
    return current, previous


def select_copy(current, previous):
    media_path(current)
    if previous:
        require_copy_id(previous)
    atomic_write(
        SELECTION,
        f"WEBNEXUS_DB_NAME={database_name(current)}\n"
        f"WEBNEXUS_MEDIA_ROOT={media_root(current)}\n"
        f"WEBNEXUS_COPY_ID={current}\n"
        f"WEBNEXUS_PREVIOUS_COPY_ID={previous}\n",
    )


def start_web(current):
    compose("up", "-d", "--no-deps", "--force-recreate", "web")
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        try:
            compose(
                "exec",
                "-T",
                "web",
                "python",
                "-c",
                HEALTH_CHECK,
                database_name(current),
                media_root(current),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
            return
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            time.sleep(1)
    raise RefreshError("The local web service did not become healthy.")


def restore_interrupted_activation():
    if not JOURNAL.exists():
        return
    saved = json.loads(JOURNAL.read_text())
    current = require_copy_id(saved["current"])
    previous = saved["previous"]
    if previous:
        require_copy_id(previous)
    media_path(current)
    print("Recovering the working copy from an interrupted switch.", flush=True)
    compose("stop", "web")
    select_copy(current, previous)
    start_web(current)
    JOURNAL.unlink()


def activate(candidate, current, previous):
    media_path(candidate)
    atomic_write(JOURNAL, json.dumps({"current": current, "previous": previous}))
    try:
        compose("stop", "web")
        select_copy(candidate, current)
        start_web(candidate)
    except (Exception, KeyboardInterrupt):
        restore_interrupted_activation()
        raise
    JOURNAL.unlink()


def db_command(command, copy_id):
    database = database_name(copy_id)
    queries = {
        "create": 'exec createdb -U "$POSTGRES_USER" -- "$1"',
        "drop": 'exec dropdb -U "$POSTGRES_USER" --if-exists -- "$1"',
    }
    compose("exec", "-T", "db", "sh", "-ec", queries[command], "sh", database)


def prune(current, previous):
    for path in COPIES.iterdir():
        if not COPY_ID.fullmatch(path.name) or path.name in (current, previous):
            continue
        if path.is_symlink() or not path.is_dir():
            continue
        try:
            db_command("drop", path.name)
            shutil.rmtree(path)
        except (OSError, subprocess.CalledProcessError):
            print(
                f"Could not remove the older local copy {path.name}.", file=sys.stderr
            )


def remote_config():
    path = STATE / "refresh.json"
    if not path.is_file():
        raise RefreshError(
            "Set the SSH destination and checkout path in .webnexus-local/refresh.json."
        )
    config = json.loads(path.read_text())
    target = config.get("ssh_target", "")
    checkout = config.get("remote_root", "")
    socket = config.get("ssh_control")
    if not isinstance(target, str) or not re.fullmatch(
        r"(?:[A-Za-z0-9_][A-Za-z0-9_.-]*@)?[A-Za-z0-9_][A-Za-z0-9_.-]*", target
    ):
        raise RefreshError("Set a valid SSH host alias or user@host in refresh.json.")
    if (
        not isinstance(checkout, str)
        or not re.fullmatch(r"/[A-Za-z0-9_./-]+", checkout)
        or any(part in ("", ".", "..") for part in checkout.rstrip("/").split("/")[1:])
        or not checkout.strip("/")
    ):
        raise RefreshError("Set an absolute remote checkout path in refresh.json.")
    if socket is not None and (not isinstance(socket, str) or not socket.strip()):
        raise RefreshError("The optional SSH control socket path is invalid.")
    return target, checkout.rstrip("/"), socket


@contextmanager
def remote_connection(target, existing):
    if existing:
        socket = str(Path(existing).expanduser())
        try:
            run(
                ["ssh", *SSH_OPTIONS, "-S", socket, "-O", "check", target],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except subprocess.CalledProcessError:
            print(
                "The configured SSH session is closed. Opening a new connection.",
                flush=True,
            )
        else:
            yield socket
            return
    with tempfile.TemporaryDirectory(prefix="webnexus-ssh-") as directory:
        socket = str(Path(directory) / "control")
        run(["ssh", *SSH_OPTIONS, "-M", "-S", socket, "-fN", target])
        try:
            yield socket
        finally:
            subprocess.run(
                ["ssh", *SSH_OPTIONS, "-S", socket, "-O", "exit", target],
                cwd=ROOT,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )


def in_container(path):
    return "/app/" + path.relative_to(ROOT).as_posix()


def check_staging_space(ssh, remote_root, current_media):
    remote = run(
        [*ssh, f"du -sb -- {shlex.quote(remote_root + '/media')}"],
        capture_output=True,
        text=True,
    )
    current = run(
        ["du", "-sb", "--", str(current_media)], capture_output=True, text=True
    )
    needed = max(int(remote.stdout.split()[0]), int(current.stdout.split()[0]))
    if shutil.disk_usage(STATE).free <= needed:
        raise RefreshError("There is not enough local disk space to stage the uploads.")


def copy_deployed_images(ssh, target, remote_root, staging, log):
    # These images are referenced by the templates but absent from the checkout.
    destination = staging / "static"
    destination.mkdir(mode=0o700)
    run(
        [
            "rsync",
            "--recursive",
            "--no-links",
            "--ignore-missing-args",
            "--files-from=-",
            "-e",
            shlex.join(ssh[:-1]),
            "--",
            f"{target}:{remote_root}/staticfiles/",
            f"{destination}/",
        ],
        input="\n".join(DEPLOYED_IMAGES) + "\n",
        text=True,
        stdout=log,
        stderr=log,
    )
    missing = sum(not (destination / image).is_file() for image in DEPLOYED_IMAGES)
    if missing:
        print(
            f"{missing} site images are missing from the deployed static files.",
            flush=True,
        )


def staged_web(candidate, *args, **kwargs):
    compose(
        "run",
        "--rm",
        "--no-deps",
        "-T",
        "-e",
        f"WEBNEXUS_DB_NAME={database_name(candidate)}",
        "-e",
        f"WEBNEXUS_MEDIA_ROOT={media_root(candidate)}",
        "web",
        "python",
        *args,
        **kwargs,
    )


def load_database(candidate, snapshot, references, log):
    staged_web(
        candidate,
        "scripts/load_snapshot.py",
        "--snapshot",
        in_container(snapshot),
        "--media-references",
        in_container(references),
        stdout=log,
        stderr=log,
    )
    staged_web(candidate, "scripts/local_admin.py", stdout=log, stderr=log)


def refresh(current, previous):
    for executable in ("ssh", "rsync"):
        if not shutil.which(executable):
            raise RefreshError(f"Install {executable} before running a refresh.")
    source_media = media_path(current)
    with os.scandir(source_media) as listing:
        has_local_uploads = next(listing, None) is not None
    target, remote_root, existing = remote_config()
    candidate = (
        datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S") + "_" + uuid4().hex[:8]
    )
    stage = COPIES / candidate
    stage.mkdir(mode=0o700)
    destination = stage / "media"
    destination.mkdir(mode=0o700)
    snapshot = stage / "snapshot.jsonl"
    references = stage / "references.jsonl"
    report = REPORTS / f"{candidate}.json"
    log_path = REPORTS / f"{candidate}.log"
    print(
        f"Staging a new local copy. Private progress log: {log_path.relative_to(ROOT)}",
        flush=True,
    )
    db_created = False
    try:
        with log_path.open("x") as log, remote_connection(target, existing) as socket:
            ssh = [
                "ssh",
                *SSH_OPTIONS,
                "-o",
                "ProxyCommand=false",
                "-o",
                "BatchMode=yes",
                "-S",
                socket,
                target,
            ]
            check_staging_space(ssh, remote_root, source_media)
            print("Reading database records from Linode.", flush=True)
            command = (
                f"cd -- {shlex.quote(remote_root)} && exec ./venvFiles/bin/python -B -"
            )
            with (ROOT / "scripts/export_snapshot.py").open(
                "rb"
            ) as exporter, snapshot.open("xb") as output:
                run([*ssh, command], stdin=exporter, stdout=output, stderr=log)
            with snapshot.open() as exported:
                source_commit = json.loads(exported.readline()).get("source_commit", "")
            if not re.fullmatch(r"[a-f0-9]{40}", source_commit):
                raise RefreshError("The database export has no valid source commit.")
            print(
                f"Checking and loading source commit {source_commit[:12]} into PostgreSQL.",
                flush=True,
            )
            db_command("create", candidate)
            db_created = True
            load_database(candidate, snapshot, references, log)
            snapshot.unlink()
            detail = (
                "using the current uploads as a starting point"
                if has_local_uploads
                else "starting with an empty upload folder"
            )
            print(f"Copying and checking uploads, {detail}.", flush=True)
            run(
                [
                    sys.executable,
                    "scripts/transfer_media.py",
                    "--ssh-target",
                    target,
                    "--ssh-control",
                    socket,
                    "--remote-root",
                    remote_root,
                    "--references",
                    str(references),
                    "--source-media",
                    str(source_media),
                    "--destination",
                    str(destination),
                    "--report",
                    str(report),
                ],
                stderr=log,
            )
            references.unlink()
            copy_deployed_images(ssh, target, remote_root, stage, log)
        activate(candidate, current, previous)
    except (Exception, KeyboardInterrupt):
        if not JOURNAL.exists() and selection()[0] == current:
            if db_created:
                try:
                    db_command("drop", candidate)
                except subprocess.CalledProcessError:
                    print(
                        "The unused staging database could not be removed.",
                        file=sys.stderr,
                    )
            shutil.rmtree(stage)
        print(f"Private failure log: {log_path.relative_to(ROOT)}", file=sys.stderr)
        raise
    prune(candidate, current)
    print(
        f"Refreshed from {source_commit[:12]}. Private report: {report.relative_to(ROOT)}"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rollback", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    if not SELECTION.is_file():
        raise RefreshError("Run ./scripts/init.sh first.")
    if any(path.is_symlink() for path in (STATE, COPIES, SELECTION, JOURNAL, REPORTS)):
        raise RefreshError("Local refresh state must not use symbolic links.")
    require_local_docker()
    with (STATE / "refresh.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RefreshError(
                "Another local initialization or refresh is already running."
            ) from error
        REPORTS.mkdir(mode=0o700, exist_ok=True)
        restore_interrupted_activation()
        current, previous = selection()
        if args.rollback:
            if not previous:
                raise RefreshError("There is no earlier local copy to restore.")
            media_path(previous)
            try:
                staged_web(previous, "manage.py", "migrate", "--check")
            except subprocess.CalledProcessError as error:
                raise RefreshError(
                    "The previous database did not pass the migration check. "
                    "Verify that it is reachable and use the matching application version."
                ) from error
            staged_web(previous, "scripts/local_admin.py")
            activate(previous, current, previous)
            print(f"Restored local copy {previous}.")
        else:
            refresh(current, previous)


if __name__ == "__main__":
    try:
        main()
    except (RefreshError, OSError, KeyError, ValueError) as error:
        sys.exit(f"Refresh stopped. {error}")
    except subprocess.CalledProcessError as error:
        sys.exit(
            f"Refresh stopped. {Path(error.cmd[0]).name} exited with status {error.returncode}."
        )
    except KeyboardInterrupt:
        sys.exit("Refresh interrupted.")
