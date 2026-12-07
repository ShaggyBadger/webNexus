# Linode release and PostgreSQL cutover

The live site stays on the existing MySQL stack throughout the rehearsal.
Run Linode steps from an authorized server session. Keep configuration,
uploads, backup files, snapshots, and detailed verification reports on the
server or in approved backup storage. The snapshot contains account password
hashes.

## Routine updates

On Linode, `~/restart_webnexus.sh` deploys the committed revision in
`~/webNexus`. It builds the image, collects and publishes static files,
backs up PostgreSQL before pending migrations, and recreates the web
container. Use `--dry-run` to preview the steps.

`~/update_system.sh` upgrades Ubuntu packages. Use `--app-only` to pull
the webNexus release branch and deploy it, or `--with-app` to do both.
`--health` reports disk, reboot, and website status.

## Inventory the existing stack

- Record the current Git commit, app service and worker units, timers and
  cron jobs, database version, and every process that writes to the database
  or upload tree. Record how to stop and restart each writer.
- Record how the current proxy sets the forwarded scheme and host, serves
  public assets, and protects uploaded documents. Verify the loopback port
  for the candidate and the proxy's version, configuration test, and reload
  commands. Preserve the current public DNS and TLS configuration.
- Identify production integration settings and how they are supplied. Record
  setting names only. Verify GitHub push and server Git credentials and check
  for any hook, workflow, timer, or other integration that deploys on push.
- Measure available memory and disk. Allow room for the existing stack, a
  restored MySQL rehearsal database, the PostgreSQL database, image builds,
  snapshots, and a second media tree. Check the existing backup and restore
  procedure before using it for the rehearsal.

## Build the candidate

Use separate checkouts, Compose project names, private environment files,
listen ports, database volumes, and data directories for rehearsal and live
PostgreSQL. Keep the old checkout and service definitions available for
rollback. Use an isolated checkout on Linode to pull the release.
Set `WEBNEXUS_RELEASE_REF` to the published branch and
`WEBNEXUS_RELEASE_SHA` to its reviewed commit.

```sh
git pull --ff-only origin "$WEBNEXUS_RELEASE_REF"
test "$(git rev-parse HEAD)" = "$WEBNEXUS_RELEASE_SHA"
```

Prepare a private Compose environment file with the full
`WEBNEXUS_RELEASE_SHA`, `WEBNEXUS_APP_ENV_FILE`, `WEBNEXUS_DB_ENV_FILE`,
`WEBNEXUS_POSTGRES_ADMIN_PASSWORD_FILE`, and absolute
`WEBNEXUS_DATA_DIR`. Set `WEBNEXUS_WEB_PORT` to the reserved loopback port.
Use a release-specific rehearsal project name. The app environment supplies
`DJANGO_SECRET_KEY`, `WEBNEXUS_ALLOWED_HOSTS`, any
`WEBNEXUS_CSRF_TRUSTED_ORIGINS`, and the enabled integration settings. Set
`WEBNEXUS_REHEARSAL=1` for the rehearsal. The database environment supplies
`WEBNEXUS_DB_NAME`, `WEBNEXUS_DB_USER`, and `WEBNEXUS_DB_PASSWORD`. Generate
a separate PostgreSQL administrative password and store it in the file
referenced by `WEBNEXUS_POSTGRES_ADMIN_PASSWORD_FILE`. Keep these files
outside the checkout and readable only by their intended users.

Create the candidate's `media`, `staticfiles`, `logs`, and
`legacy-static` directories under its data directory with ownership for the
configured container user. Use a non-root release account for the import
steps and set `WEBNEXUS_APP_UID` and `WEBNEXUS_APP_GID` to that account's
numeric IDs so both environments can open the private import files. Allow
the proxy to read collected static assets.
Copy any site assets supplied by the existing Linode static tree into
`legacy-static` before collecting static files. Use an ephemeral test proxy
or an access-restricted route for rehearsal with the existing forwarded
scheme and host settings. The production proxy should serve static assets
and send protected download requests to Django.

```sh
production() {
    docker compose --project-name "$WEBNEXUS_COMPOSE_PROJECT" \
        --env-file "$WEBNEXUS_COMPOSE_ENV" -f compose.production.yaml "$@"
}

production build web db
production up -d --wait db
```

## Restore and verify the candidate

Restore the production MySQL backup into a separate database instance using
the source schema's version and settings. Use the old release checkout for
migration history and a private MySQL config that points at the rehearsal
restore. Give the config file mode 0600 and set `MYSQL_HOST`,
`MYSQL_PORT`, `MYSQL_DB`, `MYSQL_USER`, and `MYSQL_PASSWORD`. Use a
read-only MySQL account for export. Keep the restore and its exported files
on Linode. Test the
export/import against a synthetic database before using production data.

Create a fresh PostgreSQL target for each rehearsal or final import with
the name `webnexus_import_<UTC YYYYMMDDhhmmss>_<8 lowercase hex digits>`.
Set it as `WEBNEXUS_DB_NAME` in the database environment file and as
`WEBNEXUS_TARGET_DATABASE` in the shell. Use a fresh Compose volume for the
initial bootstrap, which creates this database and its application owner.
Use a new mode-0700 import artifacts directory outside either media tree.
Mount it into the app container only for the import.

```sh
umask 077
cd "$WEBNEXUS_SOURCE_CHECKOUT"
"$WEBNEXUS_SOURCE_PYTHON" "$WEBNEXUS_RELEASE_CHECKOUT/scripts/export_production_snapshot.py" \
    --mysql-config "$WEBNEXUS_SOURCE_MYSQL_CONFIG" \
    --snapshot "$WEBNEXUS_IMPORT_DIR/snapshot.jsonl"

cd "$WEBNEXUS_RELEASE_CHECKOUT"
production run --rm --no-deps \
    -v "$WEBNEXUS_RELEASE_CHECKOUT:/release-checkout:ro" \
    -v "$WEBNEXUS_IMPORT_DIR:/private" \
    web python scripts/load_production_snapshot.py \
        --snapshot /private/snapshot.jsonl \
        --media-references /private/media.jsonl \
        --release-checkout /release-checkout \
        --target-database "$WEBNEXUS_TARGET_DATABASE"
```

Copy the matching backup media tree into the candidate's separate writable
media directory. Keep the original media and backup untouched. Verify the
entire copy and database references using the source and staged directories.
Record pre-existing missing references separately from a checksum mismatch
or incomplete copy.

```sh
python3 scripts/verify_production_media.py \
    --source "$WEBNEXUS_BACKUP_MEDIA" \
    --destination "$WEBNEXUS_DATA_DIR/media" \
    --references "$WEBNEXUS_IMPORT_DIR/media.jsonl" \
    --report "$WEBNEXUS_IMPORT_DIR/media-report.json"

production run --rm --no-deps web python manage.py collectstatic --noinput
production run --rm --no-deps web python manage.py migrate --check
production run --rm --no-deps web python manage.py check --deploy --fail-level WARNING
production up -d --wait web
```

Confirm the image identifies the expected release SHA before testing the
candidate through the rehearsal proxy.

```sh
test "$(docker image inspect "webnexus:$WEBNEXUS_RELEASE_SHA" \
    --format '{{index .Config.Labels "org.opencontainers.image.revision"}}')" \
    = "$WEBNEXUS_RELEASE_SHA"
```

Verify database readiness, HTTPS,
static assets, existing-account login, ATG manual entry and history, an
official chart and a Veeder-backed chart, a CoreStarterPack download, and
DMS access with authorized and unauthorized users. Also verify a retained
upload and compare a downloaded PDF with its stored checksum. Test enabled
integrations using test destinations or credentials. Use the rehearsal
database for all smoke-test writes.

Recreate the web container and repeat the health and retained-data checks.
Restore the pre-change backup in isolation again and verify that the
previous app can serve it. Record import and media-copy times, smoke-test and
rollback times, existing source issues, and any failed checks. Share the
estimated write freeze and rehearsal results before requesting approval for
the public switch.

## Cutover and rollback

During the approved window, put the site into maintenance mode and pause
all scheduled and background writers. Take and verify a final MySQL and
media backup. Repeat the proven conversion into a fresh production
PostgreSQL target and use production integration settings. Run the smoke
checks through a restricted route while public writes are paused. Verify the
proxy configuration, switch its upstream to the new web container, verify
public HTTPS and readiness, then resume writes and scheduled jobs.

If a check fails before PostgreSQL accepts production writes, route back to
the old stack and resume its writers. After PostgreSQL accepts writes, keep
new writes paused during recovery and preserve the database and media
changes for reconciliation before routing back. Keep the old stack and
backups through the rollback window agreed at approval. Confirm PostgreSQL
backups and restore coverage for subsequent releases.
