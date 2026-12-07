#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

checkout="$HOME/webNexus"
state="$HOME/.local/share/webnexus-production"
env_file="$state/compose.env"
public_static=/var/www/webnexus-635e8e4
site=https://thejoshproject.xyz

health() {
    curl -fsS --max-time 10 "$site/system/health/" |
        python3 -c 'import json,sys; assert json.load(sys.stdin)["db_status"] == "DB_READY"'
}

usage() {
    printf '%s\n' 'Usage: restart_webnexus.sh [--health | --dry-run]' \
        'Deploy the committed code in ~/webNexus. The PostgreSQL container and data are reused.'
}

[[ $# -le 1 ]] || { usage >&2; exit 2; }

case "${1:-}" in
    --health)
        health
        docker ps --filter label=com.docker.compose.project=webnexus-production \
            --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}'
        exit 0 ;;
    --dry-run)
        sha=$(git -C "$checkout" rev-parse HEAD)
        printf '%s\n' "Release: $sha" \
            'Build the release images, verify PostgreSQL, run deployment checks, and collect static files.' \
            'Back up PostgreSQL before pending migrations, publish static files, and recreate the web container.' \
            'Check the deployed image and public HTTPS health.'
        exit 0 ;;
    --help|-h) usage; exit 0 ;;
    '') ;;
    *) usage >&2; exit 2 ;;
esac

if [[ $EUID == 0 ]]; then
    echo 'Run this script as the deployment user, without sudo.' >&2
    exit 1
fi

exec 9>"$state/release.lock"
flock -n 9 || { echo 'A webNexus release is already in progress.' >&2; exit 1; }

if [[ -n $(git --no-optional-locks -C "$checkout" status --porcelain) ]]; then
    echo 'Commit or move changes in ~/webNexus before deploying.' >&2
    exit 1
fi

sha=$(git -C "$checkout" rev-parse HEAD)
previous_sha=$(sed -n 's/^WEBNEXUS_RELEASE_SHA=//p' "$env_file")
if ! git -C "$checkout" merge-base --is-ancestor "$previous_sha" "$sha"; then
    echo 'The checkout does not contain the currently deployed release.' >&2
    exit 1
fi

build_dir=$(mktemp -d "$state/build.XXXXXXXX")
updated_env=
trap 'rm -rf -- "$build_dir"; if [[ -n $updated_env ]]; then rm -f -- "$updated_env"; fi' EXIT
git -C "$checkout" archive "$sha" | tar -xf - -C "$build_dir"
export WEBNEXUS_RELEASE_SHA="$sha"

compose() {
    docker compose --project-name webnexus-production --project-directory "$build_dir" \
        --env-file "$env_file" -f "$build_dir/compose.production.yaml" "$@"
}

compose config --quiet
db=$(compose ps --all --quiet db)
if [[ -z $db ]]; then
    echo 'The production PostgreSQL container is missing.' >&2
    exit 1
fi
sudo nginx -t

echo "Building webNexus release $sha"
compose build web db
test "$(docker image inspect "webnexus:$sha" --format '{{index .Config.Labels "org.opencontainers.image.revision"}}')" = "$sha"
if [[ $(docker inspect --format '{{.State.Health.Status}}' "$db") != healthy ]]; then
    compose start --wait db
fi

compose run --rm --no-deps web python manage.py check --deploy --fail-level WARNING
compose run --rm --no-deps web python manage.py collectstatic --noinput --clear

if ! compose run --rm --no-deps web python manage.py migrate --check; then
    echo 'Backing up PostgreSQL before applying pending migrations.'
    backups="$state/private/postgres-backups"
    mkdir -p "$backups"
    temp_backup=$(mktemp "$build_dir/postgres.XXXXXXXX")
    compose exec -T db sh -ec '
        export PGPASSWORD="$WEBNEXUS_DB_PASSWORD"
        exec pg_dump -w -Fc -h 127.0.0.1 -U "$WEBNEXUS_DB_USER" -d "$WEBNEXUS_DB_NAME"
    ' > "$temp_backup"
    compose exec -T db pg_restore --list < "$temp_backup" > /dev/null
    backup="$backups/pre-release-$(date -u +%Y%m%dT%H%M%SZ)-${sha:0:7}.dump"
    mv --no-clobber -- "$temp_backup" "$backup"
    test ! -e "$temp_backup"
    sha256sum "$backup" > "$backup.sha256"
    compose run --rm --no-deps web python manage.py migrate --noinput
    compose run --rm --no-deps web python manage.py migrate --check
fi

echo 'Publishing static files and recreating the web container.'
sudo rsync -rtp --chmod=D755,F644 --no-links --delay-updates --delete-delay \
    "$state/data/staticfiles/" "$public_static/"
compose up -d --no-deps --no-build --force-recreate --wait --wait-timeout 90 web
test "$(compose ps --all --quiet db)" = "$db"
web=$(compose ps --quiet web)
test "$(docker inspect --format '{{.Config.Image}}' "$web")" = "webnexus:$sha"

updated_env=$(mktemp "$state/compose.XXXXXXXX")
sed "s/^WEBNEXUS_RELEASE_SHA=.*/WEBNEXUS_RELEASE_SHA=$sha/" "$env_file" > "$updated_env"
mv -fT -- "$updated_env" "$env_file"
updated_env=
sudo systemctl reload nginx
health
printf 'Release %s is healthy.\n' "$sha"
