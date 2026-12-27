# AWS production infrastructure

This Terraform stack is a deployment foundation for OMII in `ap-south-1`. It defines an
ECS/Fargate API, Next.js frontend and scheduled worker; private RDS PostgreSQL and Redis;
versioned, private S3 storage; ECR repositories; and a CloudFront HTTPS entry point. The ALB
only forwards requests carrying the CloudFront origin-verification header.

**This stack has not been applied or validated against an AWS account.** It provisions billable
resources, including a NAT gateway, Multi-AZ database/cache, load balancer and Fargate tasks.
Review the plan and AWS estimate before applying it.

## Prerequisites

- Terraform 1.10+ and AWS provider permissions for VPC, ECS, RDS, ElastiCache, S3, CloudFront,
  ECR, IAM and Secrets Manager.
- Configure an AWS IAM Identity Center profile or an attached/CI role. Do not put AWS access
  keys in Terraform variables or commit credentials.
- Create two Secrets Manager secrets containing the Groq API key and an HTTPS operations
  webhook URL. Supply their ARNs as `groq_secret_arn` and
  `ops_alert_webhook_secret_arn`; secret values are never Terraform inputs.
- Create an encrypted, versioned S3 bucket for Terraform state before `terraform init`. Enable
  bucket public-access blocking and restrict access to the deployment role. Terraform uses S3
  native state locking (`use_lockfile=true`). The generated database/cache credentials are stored
  in state; do not commit state files.
- Use an immutable image tag for each application container. The stack creates ECR repositories
  but does not build or push images.
- A custom domain is optional. Without one, CloudFront supplies an HTTPS hostname. A custom
  domain needs a DNS record and an ACM certificate in `us-east-1`; the value `om2` alone is not
  a valid fully qualified domain name.

## Staged apply

1. Review all defaults in `variables.tf`. Create the remote state bucket described above, then
   configure GitHub environment `production` and the OIDC deploy role as described in
   [deployment-plan.md](../../docs/deployment-plan.md).
2. Initialize and review the infrastructure plan:

   ```powershell
   terraform init `
     -backend-config='bucket=YOUR_STATE_BUCKET' `
     -backend-config='key=omii/production/terraform.tfstate' `
     -backend-config='region=ap-south-1' `
     -backend-config='encrypt=true' `
     -backend-config='use_lockfile=true'
   terraform validate
   terraform plan `
     -var='groq_secret_arn=arn:aws:secretsmanager:ap-south-1:ACCOUNT:secret:groq' `
     -var='ops_alert_webhook_secret_arn=arn:aws:secretsmanager:ap-south-1:ACCOUNT:secret:ops-webhook'
   ```

3. Apply only after reviewing the plan and its cost. The default `deploy_services = false` creates
   infrastructure and ECR repositories but does not start application services.
4. Build and push the first API and web images to the output ECR repositories using unique,
   immutable tags. Apply Terraform again with those image URIs and `deploy_services = false` so
   the one-off migration task uses the application image:

   ```powershell
   terraform apply `
     -var='groq_secret_arn=arn:aws:secretsmanager:ap-south-1:ACCOUNT:secret:groq' `
     -var='ops_alert_webhook_secret_arn=arn:aws:secretsmanager:ap-south-1:ACCOUNT:secret:ops-webhook' `
     -var='api_image=ACCOUNT.dkr.ecr.ap-south-1.amazonaws.com/omii/api:RELEASE' `
     -var='web_image=ACCOUNT.dkr.ecr.ap-south-1.amazonaws.com/omii/web:RELEASE' `
     -var='deploy_services=false'
   ```

5. Run the migration task once and check that it exits successfully:

   ```powershell
   $cluster = terraform output -raw ecs_cluster_name
   $taskDefinition = terraform output -raw migration_task_family
   $subnets = terraform output -json private_subnet_ids | ConvertFrom-Json
   $securityGroup = terraform output -raw api_security_group_id
   $network = "awsvpcConfiguration={subnets=[$($subnets -join ',')],securityGroups=[$securityGroup],assignPublicIp=DISABLED}"
   $task = aws ecs run-task --cluster $cluster --task-definition $taskDefinition `
     --launch-type FARGATE --network-configuration $network `
     --query 'tasks[0].taskArn' --output text
   aws ecs wait tasks-stopped --cluster $cluster --tasks $task
   aws ecs describe-tasks --cluster $cluster --tasks $task `
     --query 'tasks[0].containers[0].exitCode' --output text
   ```

   Do not proceed unless the final command reports `0`. Then apply again with the same immutable
   image URIs and `-var='deploy_services=true'`.
6. Verify the CloudFront HTTPS URL, `/api/backend/api/health`, worker logs, database backups and
   alert delivery. Configure the protected GitHub deployment workflow for subsequent releases;
   it runs migrations once before updating API, worker and frontend services.

The ingestion worker is created with `desired_count = 0`. Leave it stopped until source storage,
alert delivery, recovery and Phase 6 acceptance are approved. Set `worker_desired_count = 1` in a
reviewed Terraform apply to enable its scheduled jobs.

The Terraform state contains generated database and Redis credentials. Retrieve the admin key
from the output Secrets Manager ARN and share it only through the team's approved secret channel.

## Runtime configuration

Terraform injects `GROQ_API_KEY` from Secrets Manager and sets `GROQ_QUERY_MODEL` and
`GROQ_ANSWER_MODEL` to one of the supported model IDs. Optionally set both
`llm_input_usd_per_million_tokens` and `llm_output_usd_per_million_tokens` using current Groq
pricing; leaving both unset disables estimated-cost reporting.

The ingestion pipeline uploads crawled documents to `RAW_STORAGE_S3_BUCKET` and records their
S3 URI; local files remain the working copy for extraction. The adapter has unit coverage but has
not been tested against AWS. Verify uploads and restores in a dedicated non-production account.
Run database migrations and the Phase 6 acceptance checks in that environment before launch.
