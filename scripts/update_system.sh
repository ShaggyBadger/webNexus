#!/usr/bin/env bash
set -euo pipefail

checkout="$HOME/webNexus"
release_branch=release/linode-postgres
restart="$HOME/restart_webnexus.sh"
mode=system
dry_run=0

usage() {
    cat <<'EOF'
Usage: update_system.sh [--health | --app-only | --with-app] [--dry-run]

Default       Upgrade Ubuntu packages and check webNexus.
--app-only    Pull the release branch with Git and deploy webNexus.
--with-app    Upgrade Ubuntu packages, then pull and deploy webNexus.
--health      Report disk usage, reboot status, and webNexus health.
--dry-run     Show the selected steps without running them.
EOF
}

for arg in "$@"; do
    case "$arg" in
        --health|--app-only|--with-app)
            [[ $mode == system ]] || { usage >&2; exit 2; }
            mode="${arg#--}" ;;
        --dry-run) dry_run=1 ;;
        --help|-h) usage; exit 0 ;;
        *) usage >&2; exit 2 ;;
    esac
done

run() {
    if (( dry_run )); then
        printf '[dry-run]'
        printf ' %q' "$@"
        printf '\n'
    else
        "$@"
    fi
}

report_health() {
    df -h /
    if [[ -f /var/run/reboot-required ]]; then
        echo 'Ubuntu updates require a reboot.'
    fi
    "$restart" --health
}

if [[ $mode == health ]]; then
    report_health
    exit 0
fi

if [[ $EUID == 0 ]]; then
    echo 'Run this script as the deployment user, without sudo.' >&2
    exit 1
fi

if [[ $mode != system ]]; then
    if [[ $(git -C "$checkout" branch --show-current) != "$release_branch" ||
        -n $(git --no-optional-locks -C "$checkout" status --porcelain) ]]; then
        echo "Put ~/webNexus on a clean $release_branch checkout before updating." >&2
        exit 1
    fi
fi

if [[ $mode != app-only ]]; then
    run sudo apt-get update
    run sudo apt-get upgrade
    run sudo apt-get check
fi

if [[ $mode != system ]]; then
    run git -C "$checkout" pull --ff-only origin "$release_branch"
    if (( dry_run )); then
        "$restart" --dry-run
    else
        "$restart"
    fi
fi

if (( ! dry_run )); then
    report_health
fi
