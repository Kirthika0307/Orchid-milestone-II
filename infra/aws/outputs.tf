output "application_url" {
  description = "HTTPS URL for the application."
  value       = "https://${var.custom_domain_name != null ? var.custom_domain_name : aws_cloudfront_distribution.app.domain_name}"
}

output "cloudfront_domain" {
  description = "CloudFront hostname. Add a DNS alias separately if using a custom domain."
  value       = aws_cloudfront_distribution.app.domain_name
}

output "api_ecr_repository" {
  description = "ECR repository for the API container."
  value       = aws_ecr_repository.api.repository_url
}

output "web_ecr_repository" {
  description = "ECR repository for the Next.js container."
  value       = aws_ecr_repository.web.repository_url
}

output "raw_pdf_bucket" {
  description = "Private, versioned S3 bucket reserved for the raw PDF archive."
  value       = aws_s3_bucket.raw.bucket
}

output "database_endpoint" {
  description = "Private RDS endpoint; credentials are stored in Secrets Manager."
  value       = aws_db_instance.app.address
}

output "admin_api_key_secret_arn" {
  description = "Secrets Manager ARN containing the generated admin API key."
  value       = aws_secretsmanager_secret.admin_key.arn
}

output "ecs_cluster_name" {
  description = "ECS cluster used by the production services."
  value       = aws_ecs_cluster.app.name
}

output "api_service_name" {
  description = "ECS API service name."
  value       = "${var.name_prefix}-api"
}

output "worker_service_name" {
  description = "ECS ingestion worker service name."
  value       = "${var.name_prefix}-worker"
}

output "web_service_name" {
  description = "ECS frontend service name."
  value       = "${var.name_prefix}-web"
}

output "api_task_family" {
  description = "ECS API task-definition family."
  value       = aws_ecs_task_definition.api.family
}

output "worker_task_family" {
  description = "ECS ingestion worker task-definition family."
  value       = aws_ecs_task_definition.worker.family
}

output "web_task_family" {
  description = "ECS frontend task-definition family."
  value       = aws_ecs_task_definition.web.family
}

output "migration_task_family" {
  description = "One-off ECS task-definition family for Alembic migrations."
  value       = aws_ecs_task_definition.migration.family
}

output "private_subnet_ids" {
  description = "Private subnets for ECS tasks."
  value       = [for subnet in aws_subnet.private : subnet.id]
}

output "api_security_group_id" {
  description = "Security group attached to API and worker tasks."
  value       = aws_security_group.api.id
}
