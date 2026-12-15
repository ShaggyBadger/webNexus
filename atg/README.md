# ATG Gauge Data Intake

Staff enter Veeder-Root readings at `/atg/entry/` and can view past batches at
`/atg/history/`. A batch groups one or more readings from the same store
observation with the entered observation time, submitter, and notes.

## Entry and validation

- `POST /atg/api/v1/readings/validate-preflight/` checks entered values and
  issues short-lived tokens bound to the staff user and reading values.
- `POST /atg/api/v1/reading-batches/` takes the store primary key, readings,
  preflight tokens, and optional `ticket_timestamp`, notes, and
  `preflight_override_reasons` keyed by token. The request body is JSON. A
  successful response returns the new batch ID and upload timestamp.
- The batch saves all readings and consumes all tokens in one transaction.
  Tank mapping and estimation updates run after commit.

## Correct an incorrect ticket entry

In Django admin, find the batch under **ATG → Veeder Reading Batches** and
choose **Inspect batch readings**. Select only the incorrect tank readings,
choose **Review rejection of selected accepted readings**, then confirm and
record the reason. Rejected readings stay in history and are excluded from
tank estimates. The corresponding restore action reverses a rejection made
through this workflow. Submit corrected values through the usual entry page.

## Data invariants

- Volume records Gross gallons. Decimal volume, ullage, and height retain
  their recorded precision. Printed physical capacity and the ullage endpoint
  are separate fields.
- Only accepted readings participate in tank geometry estimation. Historic
  acceptance decisions and reading IDs carry forward from the ticket schema.
- Capacity verification belongs to the canonical `tankgauge.StoreTankMapping`
  profile. A saved reading does not silently verify a profile.
- Restoring retired ticket photos or OCR requires the pre-change database and
  media backups together.

## Focused verification

```bash
docker compose run --rm --no-deps web python manage.py test atg tankgauge tankcharts
docker compose run --rm --no-deps web python manage.py check
docker compose run --rm --no-deps web python manage.py makemigrations --check --dry-run
```
