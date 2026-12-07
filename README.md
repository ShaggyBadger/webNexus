# webNexus

webNexus is a Django-based field operations command center for fuel and tank
data workflows.

## Before Working

1. Read the relevant documents in [`instructions/`](instructions/), especially:
   - [`development_conventions.md`](instructions/development_conventions.md)
   - [`progress_state.json`](instructions/progress_state.json)
   - [`api_contracts.json`](instructions/api_contracts.json) for API changes
   - [`database_schema.dbml`](instructions/database_schema.dbml) for database work
2. Check the current initiative and active plans before making non-trivial changes.
3. When touching an app, check for that app's `README.md`.
4. If the app has no README, prompt the project owner before implementation and
   ask whether an app-specific README should be created.

## App README Standard

Each substantial Django app should have a concise, maintained `README.md` that
documents:

- purpose, operational boundary, and ownership
- package structure and module responsibilities
- data flow and integration points
- architectural invariants and important decisions
- app-specific configuration, versioning, and naming rules
- focused test and validation commands
- maintenance instructions and a short change history when useful

Keep responsibilities in focused modules. Update the app README when behavior,
structure, public contracts, or maintenance procedures change. Do not turn it
into a duplicate of the project-wide conventions; document only app-specific
knowledge and link back here or to `instructions/` when appropriate.

## Run webNexus locally

Install Docker with Compose, Python 3, `flock`, and the OpenSSH and rsync
clients. From the repository root, run:

```bash
./scripts/init.sh
```

Open http://localhost:8000 and sign in with the local admin created during setup.
Django runs against PostgreSQL in Compose. The database port stays inside the
Compose network. Source edits reload in the web container. Local emails appear
in the web container logs. Live checkout is disabled.

Run `./scripts/init.sh --reset-admin-password` to change the password for
`webnexus-local-admin`.

### Refresh from Linode

Run the refresh on the laptop. Create `.webnexus-local/refresh.json` with your own
SSH destination and the absolute path to the checkout on Linode:

```json
{
  "ssh_target": "your-ssh-host-alias",
  "remote_root": "/path/to/server/checkout"
}
```

If you already have an SSH session with a control socket, you can add
`"ssh_control": "~/.ssh/your-control-socket"`. Otherwise the script opens its own
SSH session and prompts if needed. Test your normal SSH login first so the
server is already in your known hosts.

```bash
./scripts/refresh-from-linode.sh
```

The script reads the live MySQL database and uploads over SSH. It checks the
new PostgreSQL database and media before switching both together. A successful
refresh replaces edits you made to local records and uploads. Your source code
edits stay in place. The first run copies all uploads, and later runs transfer
only changes. The refresh also copies the site images that exist only on the
deployed server. Keep room for the active copy, the preceding copy, and a staging
copy while the refresh runs.

The script prints the path to a private report under `.webnexus-local/reports/`.
Files already missing on Linode are listed in that report. If a transfer,
migration, or health check fails, fix the reported issue and retry. A failed
refresh keeps the prior working copy. If a switch is interrupted, the next run
recovers the prior working copy first.

```bash
./scripts/refresh-from-linode.sh --rollback
```

Rollback switches to the preceding local copy and works without SSH. If the
previous database predates a schema change, use the matching application
version. Keep `.webnexus-local/` private. It contains data, files, and local
credentials.

## Development commands

```bash
docker compose run --rm --no-deps web python manage.py check
docker compose run --rm --no-deps web python manage.py test
docker compose run --rm --no-deps web python manage.py makemigrations --check --dry-run
docker compose run --rm --no-deps web black .
```

Use focused tests during development, then run the broadest practical
verification before completing substantial work.

## Linode releases

The [Linode release runbook](docs/linode-release.md) covers building the
production image, staging the PostgreSQL import, verifying the release, and
rehearsing rollback before switching public traffic.

## Public Repository Rules

This is public-repository documentation and source code.

- Never commit passwords, tokens, API keys, private keys, database dumps, or
  `.env` files.
- Do not publish private infrastructure details, personal data, or sensitive
  operational records.
- Use placeholders and environment-variable names in examples.
- Review generated files and documentation for secrets before committing.
- Preserve raw operational data only in approved private storage, never in the
  public repository.

## Documentation Workflow

For a non-trivial change:

1. Read `instructions/` and the README for every app being changed.
2. If an app README is missing, stop and ask whether to create one.
3. Create or update the relevant plan under `instructions/` before coding.
4. Keep `instructions/progress_state.json` current during implementation.
5. Update API contracts, DBML, app READMEs, and tests when applicable.
6. Archive completed plans and update the progress state when the work is done.

Keep documentation concise, explicit, and useful to the next contributor.
