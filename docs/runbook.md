# Operations runbook

This runbook describes the repository's container setup and operational safeguards. The AWS
Terraform scaffold in [infra/aws/README.md](../infra/aws/README.md) has not been applied or
validated against an account; this is not evidence of a production deployment.

## Start and inspect the local stack

1. Copy `.env.example` to `.env` and replace the development database password.
2. Run `docker compose up -d --build`.
3. Apply schema changes with `docker compose run --rm api alembic upgrade head`.
4. Check `http://localhost:8000/api/health`. `db` must be `ok`.
5. Inspect service output with `docker compose logs --tail=200 api worker`.

The worker runs a monthly full ingestion on the first day of each month at 02:00 UTC. If the
`nsq_alerts` source is enabled, it also runs that source each Monday at 04:00 UTC. The scheduler
retries failed pipeline runs three times with exponential backoff. Configure
`OPS_ALERT_WEBHOOK_URL` to receive alerts; without it, failures are logged but cannot be delivered
to an external alert channel. The current NSQ source remains disabled in `config/sources.yaml`, so
weekly NSQ ingestion is intentionally not scheduled.

To run a pipeline manually:

```powershell
docker compose run --rm worker python -m ingestion.pipeline
docker compose run --rm worker python -m ingestion.pipeline --source ct18_rdna
```

## Review queue and operational metrics

Set `ADMIN_API_KEY` to a randomly generated secret of at least 32 characters before using the
admin endpoints. The key is never stored by the admin page; enter it at `/admin` for the current
browser session only.

- `GET /admin/ingest` reports the most recently recorded dataset run.
- `POST /admin/ingest` queues a run for all enabled sources. Provide `{"source_ids":["ct18_rdna"]}`
  to select enabled sources.
- `GET /admin/review` lists unresolved review items.
- `POST /admin/review/{id}` with `{"resolved":true}` marks an item reviewed.
- `GET /admin/metrics` reports dataset freshness, review counts, search/no-match/fallback rates,
  validator failures, hashed frequent no-match queries, and estimated LLM token cost.

All admin endpoints require `X-API-Key`. Review resolution currently records only the reviewed
state; it does not edit an approval record or persist a corrected extraction. Apply data corrections
through the established manual review process and re-run the pipeline as appropriate.

## Stale data, failed ingestion, and LLM outage

- A daily check alerts when there has been no successful dataset publish for over 45 days.
- The worker sends a webhook alert after an ingestion run exhausts its retries. Verify the source
  listing and document layout, inspect worker logs, correct source/header configuration, and rerun
  the affected source.
- LLM fallback rates are monitored when LLM use is enabled. Check the configured provider key,
  provider status, and `GROQ_API_KEY`; structured search remains available during an outage.
- Inspect `/admin/metrics` after an incident. No-match query text is not stored in metrics; only
  short SHA-256 prefixes are retained.

## Database restore and data retention

Before applying migrations or changing production infrastructure, take and verify a PostgreSQL
backup using the managed database's snapshot tooling. For a local backup, use `pg_dump` against
the configured database and store the dump outside the repository. Never run the integration tests
against a database containing application data: they truncate tables.

Raw PDFs currently live in the shared local Docker volume `rawdata`. This is suitable only for
development. A production deployment must configure durable S3-compatible object storage and
backups for both the database and raw documents before ingesting live data.

## Production security checklist

- Set `APP_ENV=prod`, `DATABASE_URL`, `REDIS_URL`, `ADMIN_API_KEY` (32+ random characters),
  `OPS_ALERT_WEBHOOK_URL`, and exact HTTPS `CORS_ORIGINS`.
- Place the API behind a TLS-terminating reverse proxy and do not expose it directly to the public
  internet. Set `TRUSTED_PROXY_COUNT` to the exact trusted forwarding chain, and configure that
  proxy to overwrite—not append untrusted client-supplied—`X-Forwarded-For`.
- Keep the admin key and LLM key in the platform's secret manager. Rotate exposed or suspected
  keys immediately.
- Enable managed PostgreSQL backups, Redis availability monitoring, durable raw-document storage,
  dependency scanning, HTTPS, and alert delivery.
- The compose file is for local development, not a production deployment recipe.

## Dependency-audit exception

As of 2026-12-26, GitHub advisory
[GHSA-rr9w-vmjp-9cg9](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9) reports a moderate
availability issue in Pillow versions through 13.0.0 and lists no patched release. The CI audit
temporarily allowlists `CVE-2026-137940` so other findings still fail the build. The affected
`ImageMath` divide/modulo path is not used by this application, and the service does not accept
user-uploaded images. Remove the exception and upgrade Pillow as soon as an upstream fix is
available; continue reviewing the advisory and audit output.

## Known release blockers

Dataset run status and record-count checks are present, but records are still updated in shared
tables during ingestion. There is no dataset-scoped shadow table or atomic blue/green switch yet.
Do not treat a successful run marker as a verified blue/green publish. Real-data gold-set spot
checks, manual safety review, external alert simulation, load testing, and runbook use by a second
operator are also required before launch. When `RAW_STORAGE_S3_BUCKET` is set in the task
environment, new crawled raw PDFs are archived to S3. The archive adapter has not been tested
against AWS; verify uploads and restores in a non-production account before enabling scheduled
production ingestion.
