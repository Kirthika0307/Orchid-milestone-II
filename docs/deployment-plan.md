# OMII deployment plan

This plan covers deployment of the current Next.js OMII frontend and the FastAPI backend,
including PostgreSQL/pgvector, Redis, scheduled ingestion, raw-document storage, HTTPS,
monitoring, and release verification. The target is AWS `ap-south-1`, using the Terraform
scaffold in [infra/aws/](../infra/aws/). The Render test configuration is documented below.
The CloudFront-generated hostname is the default until a
valid fully qualified custom domain and certificate are supplied.

This is a rollout plan, not evidence of a deployment. The AWS Terraform has not been applied, and
production readiness criteria remain open in the [implementation plan](implementation-plan.md)
and [operations runbook](runbook.md).

## Render backend smoke deployment

The root [render.yaml](../render.yaml) describes a **temporary free test deployment** of the API
in Singapore, with Render Postgres and Key Value. It is not production: free web services spin
down when idle, and free Postgres expires 30 days after creation. The API starts with a single
instance and runs Alembic migrations at startup; do not scale it or put production data there.

To deploy it, open the Render Dashboard, create a Blueprint from the GitHub repository's `main`
branch, and provide the prompted `GROQ_API_KEY` and HTTPS `OPS_ALERT_WEBHOOK_URL` values. Use a
newly rotated Groq key; never add either secret to `render.yaml` or GitHub. Render generates the
`ADMIN_API_KEY`, and the Blueprint references the internal database and Redis-compatible
connection URLs. After the deploy succeeds, verify `/api/health` and `/openapi.json`.

This smoke setup intentionally does not deploy the ingestion worker or S3 archiving. The Phase 6
data-publish safeguards and staging acceptance still block production use. To make this a
persistent production deployment, choose paid Render plans, move migrations to `preDeployCommand`,
configure an approved frontend CORS origin and alert receiver, and complete the data recovery and
safety acceptance gates before importing real data.

## Deployment scope and topology

- **Frontend:** the latest Next.js application in `web/`, packaged by `web/Dockerfile`. CloudFront
  serves it over HTTPS and forwards requests to the web container through an ALB.
- **Backend API:** FastAPI from `app/`, packaged by the root `Dockerfile` and run as an ECS/Fargate
  service in private subnets.
- **Ingestion worker:** a separate Fargate task using the backend image and
  `python -m ingestion.scheduler`.
- **Database:** private RDS PostgreSQL with pgvector and `pg_trgm`, migrations managed by Alembic.
- **Cache:** private, TLS-enabled Redis/ElastiCache for rate limits, search caching and operational
  counters.
- **Raw source archive:** private, encrypted, versioned S3 bucket. The crawler retains a local
  working copy for extraction and records the S3 URI for each archived document.
- **Secrets:** AWS Secrets Manager for database/cache URLs, admin key, Groq key and alert webhook.
- **Images and logs:** immutable images in ECR; service logs in CloudWatch Logs.

The frontend calls the API through its Next.js backend proxy at `/api/backend/*`; browsers must
not call the private API directly. Keep the API, database, cache and worker off public subnets.

## Blocking decisions and prerequisites

Complete these before a production apply:

1. **Validate Groq model compatibility.** Groq runtime configuration, the SDK client, Terraform
   secret injection and CI evaluation wiring are implemented. Before production, run the
   `openai/gpt-oss-120b` and `qwen/qwen3.6-27b` tool-call/structured-output smoke tests and live
   staging safety/evaluation gates. A configured `GROQ_API_KEY` alone does not prove compatibility.
2. **Review Terraform against the target account.** The stack accepts a Groq secret ARN, supported
   model IDs and optional token rates, and has an S3 remote-state backend. Confirm current RDS
   pgvector availability and the supported PostgreSQL engine version in `ap-south-1`; inspect
   costs and all replacements before apply.
3. **Bootstrap and protect Terraform state.** Create an encrypted, access-controlled, versioned
   state bucket before initialization; S3 state locking is enabled by the workflow. Terraform
   state includes generated database, Redis and admin secrets. Do not commit state, plan files or
   credentials.
4. **Provide AWS access securely.** Use IAM Identity Center for bootstrap and GitHub OIDC for
   deployments. Configure a protected GitHub `production` environment with required reviewers
   and `AWS_DEPLOY_ROLE_ARN`, `TF_STATE_BUCKET`, and `TF_STATE_KEY` variables. Restrict the OIDC
   trust policy to this repository and environment; never store AWS access keys in the repository.
   Grant only required ECR push/read, ECS describe/register/run/update, `iam:PassRole` for the
   application task roles, and remote-state bucket read/lock permissions to the deploy role.
5. **Create a real alert endpoint.** Store an HTTPS webhook URL in Secrets Manager and confirm its
   receiver accepts the alert payloads used by the worker.
6. **Decide DNS.** CloudFront can issue a generated HTTPS hostname. For a custom hostname, provide
   a fully qualified domain, configure DNS, and request an ACM certificate in `us-east-1`.
7. **Resolve data-publish risk.** Ingestion currently updates shared approval records. There is
   no dataset-scoped shadow dataset and atomic blue/green publish or rollback. Until that is
   implemented and tested, production ingestion must have an approved backup/restore procedure,
   operator supervision and a documented maintenance window.

## Phase A: pre-deployment readiness

1. Review the Phase 6 tasks and exit criteria in [implementation-plan.md](implementation-plan.md).
2. Use a dedicated AWS non-production account/environment first. Confirm budget, service quotas,
   region, VPC CIDR, retention, availability and expected monthly cost. The current scaffold
   includes billable NAT, Multi-AZ RDS/Redis, ALB, CloudFront and Fargate resources.
3. Run model-compatibility tests in staging for tool calling and structured output on both allowed
   Groq model IDs with `GROQ_API_KEY` set in the staging environment:
   `python scripts/groq_smoke_test.py`. This makes four small provider calls; run it only when
   those calls are approved. Confirm token/cost reporting with current rates; keep rates unset
   until prices have been verified.
4. Run the complete local checks: Python lint/type/unit tests, PostgreSQL integration tests,
   migrations, frontend lint/build/Playwright, offline and LLM-backed evaluation gates, and
   dependency audits. Required release suites must fail if skipped or unavailable.
5. Confirm there is a reviewed real-data gold set. The checked-in fixture dataset is not a
   substitute for a full-data release evaluation.
6. Create a release commit/tag and record the exact source revision, prompt version, model IDs,
   schema revision and image digests.

## Phase B: build and publish images

The protected `Deploy production` GitHub Actions workflow builds from the exact commit that passed
main-branch CI, pushes API and web images with unique immutable tags, and deploys resolved ECR
image digests. Releases are serialized. Manual `workflow_dispatch` is also available, but still
requires approval through the protected `production` environment.

For the initial deployment only, build and push images manually to the ECR repositories created
by Terraform. Use a unique release tag because ECR tags are immutable.

From the repository root, after authenticating Docker to the AWS ECR registry:

```powershell
docker build --pull -t <api-ecr-repository>:<git-sha> .
docker build --pull -t <web-ecr-repository>:<git-sha> .\web
docker push <api-ecr-repository>:<git-sha>
docker push <web-ecr-repository>:<git-sha>
```

Record the pushed image digests. Do not deploy mutable `latest` tags. The API image contains the
FastAPI app, ingestion code and migration files; the web image is the standalone Next.js build.

## Phase C: provision AWS infrastructure

Follow [infra/aws/README.md](../infra/aws/README.md) and:

1. Create an encrypted, versioned state bucket and configure the remote S3 backend before
   sharing or applying state. The deployment workflow initializes it with `use_lockfile=true`.
2. Initialize and validate Terraform. Review provider changes and the full plan.
3. Supply the Groq key and alert-webhook **secret ARNs**, region and reviewed infrastructure
   sizing as Terraform variables. Secret values must stay in Secrets Manager.
4. First apply with `deploy_services = false` to create network, database, cache, bucket, ECR,
   logging, IAM and CloudFront/ALB infrastructure without starting the application.
5. Inspect database backups, deletion protection, subnet/security-group rules, CloudFront origin
   protection, Secrets Manager policies, S3 public-access blocks and CloudWatch retention.
6. On first deployment, update Terraform with the initial API/web image URIs while keeping
   `deploy_services = false`, run the migration task once, and verify its exit code is zero. Then
   apply with `deploy_services = true`.
7. Verify the CloudFront hostname and ALB origin restriction before exposing the URL to users.
   Subsequent releases use the protected GitHub workflow; it migrates once before updating API,
   worker and frontend services.

Do not use a custom domain unless the ACM certificate and DNS record are ready. Terraform plans
can include replacement or deletion of stateful resources; stop and investigate any unexpected
RDS, S3, or networking replacement.

## Phase D: initialize database and application

1. Wait for ECS tasks and managed services to become healthy. Check CloudWatch logs without
   printing secret values.
2. The deployment workflow registers a one-off migration task using the exact release API image
   and production database secret, runs `alembic upgrade head` once, and stops if it fails. Do not
   run migrations independently from multiple application replicas.
3. Verify PostgreSQL has `vector` and `pg_trgm`, the expected migration revision, and an empty or
   explicitly approved dataset before ingestion.
4. Verify Redis connectivity and TLS from the API task. Verify the API health endpoint and the
   web-to-API proxy path.
5. Check the configured CORS origin, trusted proxy count and forwarded-IP behavior through
   CloudFront/ALB. The API should accept the actual trusted chain, not an assumed hop count.
6. Verify the admin key and Groq key are available only as task-injected secrets and never appear
   in task definitions as plain environment values, browser responses or logs.
7. The worker service defaults to zero running tasks. Keep it stopped until source storage, alert
   delivery, ingestion recovery and dataset publish safeguards are verified; explicitly set
   `worker_desired_count = 1` only after acceptance.

## Phase E: staging acceptance

Deploy the same image digests and infrastructure shape to staging, using a separate database,
bucket and secrets. Never point destructive integration tests or fixture loaders at production.

Run and record these checks:

- **Frontend:** HTTPS landing/search pages load; filters, record details, comparison, trends,
  sources, CSV export and admin route behave as expected. Run Playwright against the deployed
  staging URL.
- **API:** `/api/backend/api/health` reports the database healthy through the frontend proxy;
  `/api/backend/api/facets`, `/api/backend/api/sources`, `/api/backend/api/trends`, search,
  record detail and export return the expected schemas and disclaimers.
- **Proxy/security:** `/api/backend/*` reaches the API; direct public API access is blocked; HTTP
  redirects to HTTPS; admin routes reject absent/invalid API keys; rate limits, security headers
  and trusted proxy IP selection are verified.
- **Groq:** selected query/answer model IDs pass tool-call and structured-output smoke tests;
  citations/entities are validated; no-match and medical-advice guardrails work; key/model
  failures preserve structured search and produce the approved fallback.
- **Data:** run migrations, load the staging dataset, verify record/source counts and S3 objects,
  restore a sample archived PDF, check provenance, then run retrieval/answer/safety evaluation
  gates on the intended gold dataset.
- **Worker/alerts:** simulate a failing ingestion run, LLM outage/fallback spike and stale-data
  threshold. Verify retries, one alert per deduplication window, alert receipt and recovery.
  Verify weekly NSQ scheduling remains off while the source is disabled.
- **Load:** run `scripts/load_test.py` with 20 users against realistic data and configured LLM.
  Require search p95 `< 500 ms` and search-with-answer p95 `< 10 s`; record errors and estimated
  Groq cost per 1,000 answer requests.
- **Recovery:** test database snapshot restore and S3 object recovery in staging. Have a second
  operator follow the runbook without coaching.

Do not proceed if an acceptance suite is skipped, there are unexplained errors, data integrity is
uncertain, safety gates fail, or latency targets are missed.

## Phase F: production launch

1. Approve the staging report, cost estimate, security review, backup/restore evidence and
   deployment change window.
2. Snapshot the production database and record the current service image digests and migration
   revision.
3. Deploy the reviewed API and frontend image digests through the protected GitHub workflow.
   It runs the migration task before updating ECS services, then waits for service stability and
   verifies the proxied API health endpoint. ECS circuit breakers roll back unhealthy services.
4. Use backward-compatible migrations while old/new application tasks may overlap.
5. Verify health, frontend routes, proxy behavior, active secrets, CloudWatch logs and admin
   metrics.
6. Run a small, explicitly approved source ingestion first. Verify source counts, S3 archival,
   review queue, alerts and data quality before enabling the monthly schedule.
7. Enable scheduled jobs only after acceptance. Keep NSQ ingestion disabled until its source is
   configured and quality-checked.
8. Monitor error rates, fallback rates, freshness, cost, database/cache health and user-facing
   latency closely for the launch window.

## Rollback and incident response

- **Bad application image:** use the prior immutable API/web image digests and redeploy. Check
  schema compatibility before rolling back code.
- **Failed migration:** stop rollout, retain logs and snapshots, and follow a reviewed forward-fix
  or restore procedure. Never run destructive downgrade against a populated database without
  explicit approval.
- **Bad ingestion/data:** pause the worker, preserve the failed run and source documents, alert the
  operator, and restore from a verified snapshot or execute the approved dataset rollback. The
  current schema does not provide atomic blue/green rollback.
- **Groq outage:** confirm the configured provider/model and status; structured search must remain
  available and answers must use only the deterministic safe fallback. Do not silently substitute
  a different unvalidated model.
- **Credential exposure:** revoke/rotate the affected Groq, admin, database, cache or webhook
  secret in its source of truth, update Secrets Manager, force task replacement, and inspect
  access logs. Do not place replacement credentials in commits or deployment logs.
- **AWS resource rollback:** use Terraform plans and review stateful-resource effects. Do not use
  `terraform destroy` as an incident response shortcut.

## Go-live checklist

- [ ] AWS account, IAM role, region, budget and encrypted remote Terraform state are ready.
- [ ] Groq provider support is implemented; chosen models pass compatibility and safety gates.
- [ ] Protected GitHub environment, OIDC role trust and deployment concurrency are configured.
- [ ] Infra Terraform is reviewed and applied in staging; state and credentials are protected.
- [ ] ECR image digests correspond to the reviewed source revision.
- [ ] Migrations, PostgreSQL extensions, Redis and S3 archive/restore are verified.
- [ ] Latest Next.js frontend and FastAPI backend are healthy behind HTTPS and the private API
      proxy.
- [ ] Real-data retrieval, answer and safety evaluations meet all targets and are enforced in CI.
- [ ] Simulated ingestion failure, LLM outage and 45-day freshness alerts are received.
- [ ] Twenty-user latency and cost targets pass.
- [ ] Backup restore and second-operator runbook exercises succeed.
- [ ] Dataset publishing is atomic or the documented supervised-ingestion/restore exception is
      formally accepted by the owner.
- [ ] Production schedule and source set are explicitly approved.

Phase 6 should remain **in progress** until every applicable criterion above and in the
[implementation plan](implementation-plan.md) has evidence of completion.
