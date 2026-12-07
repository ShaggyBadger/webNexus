#!/bin/sh
set -eu

# Keep files written to the checkout owned by the user who initialized it.
if [ "$(id -u)" -eq 0 ] && [ -d /app/.webnexus-local ]; then
    uid=$(stat -c '%u' /app/.webnexus-local)
    gid=$(stat -c '%g' /app/.webnexus-local)
    exec setpriv --reuid "$uid" --regid "$gid" --clear-groups \
        env XDG_CACHE_HOME="/tmp/webnexus-cache-$uid" "$@"
fi

exec "$@"
