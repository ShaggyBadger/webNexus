#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
umask 077

password_args=()
reset_password=false
for option in "$@"; do
    case "$option" in
        --password-stdin) password_args=(--password-stdin) ;;
        --reset-admin-password) reset_password=true ;;
        *)
            printf 'Usage: %s [--reset-admin-password] [--password-stdin]\n' "$0" >&2
            exit 2
            ;;
    esac
done

state=.webnexus-local
compose=(docker compose -f compose.yaml)

python3 - <<'PY'
from scripts.refresh_snapshots import RefreshError, require_local_docker

try:
    require_local_docker()
except RefreshError as error:
    raise SystemExit(error) from None
PY

if "$reset_password" && [[ ! -f "$state/initialized" ]]; then
    printf '%s\n' 'Initialize the local site before resetting the admin password.' >&2
    exit 1
fi

mkdir -p -- "$state" logs
chmod 700 -- "$state"
exec 9>"$state/refresh.lock"
if ! flock -n 9; then
    printf '%s\n' 'Another local setup or refresh is running.' >&2
    exit 1
fi

python3 - <<'PY'
from pathlib import Path
import secrets

state = Path(".webnexus-local")

if not (state / "secrets.env").exists():
    password = secrets.token_hex(32)
    key = secrets.token_hex(32)
    pending = state / "secrets.env.pending"
    pending.write_text(
        "POSTGRES_DB=webnexus_initial\n"
        "POSTGRES_USER=webnexus\n"
        f"POSTGRES_PASSWORD={password}\n"
        f"WEBNEXUS_SECRET_KEY={key}\n"
    )
    pending.replace(state / "secrets.env")

if not (state / "active.env").exists():
    (state / "copies" / "initial" / "media").mkdir(parents=True, exist_ok=True)
    pending = state / "active.env.pending"
    pending.write_text(
        "WEBNEXUS_COPY_ID=initial\n"
        "WEBNEXUS_PREVIOUS_COPY_ID=\n"
        "WEBNEXUS_DB_NAME=webnexus_initial\n"
        "WEBNEXUS_MEDIA_ROOT=/app/.webnexus-local/copies/initial/media\n"
    )
    pending.replace(state / "active.env")
PY

if [[ ! -f "$state/initialized" ]]; then
    if [[ ! -f "$state/admin.json" && ${#password_args[@]} == 0 && ! -t 0 ]]; then
        printf '%s\n' 'Run setup in a terminal to choose a local admin password.' >&2
        exit 1
    fi
    "${compose[@]}" build web </dev/null
    "${compose[@]}" up -d --wait db </dev/null
    "${compose[@]}" run --rm --no-deps -T web python manage.py migrate --noinput </dev/null

    if [[ -f "$state/admin.json" ]]; then
        "${compose[@]}" run --rm --no-deps -T web python scripts/local_admin.py </dev/null
    else
        tty_args=()
        if (( ${#password_args[@]} )); then
            tty_args=(-T)
        fi
        "${compose[@]}" run --rm --no-deps "${tty_args[@]}" web python scripts/local_admin.py "${password_args[@]}"
    fi
    touch -- "$state/initialized"
fi

if "$reset_password"; then
    tty_args=()
    if (( ${#password_args[@]} )); then
        tty_args=(-T)
    fi
    "${compose[@]}" up -d --wait db </dev/null
    "${compose[@]}" run --rm --no-deps "${tty_args[@]}" web python scripts/local_admin.py --reset "${password_args[@]}"
fi

"${compose[@]}" up -d --wait web </dev/null
printf 'Open http://localhost:%s with username webnexus-local-admin.\n' "${WEBNEXUS_WEB_PORT:-8000}"
