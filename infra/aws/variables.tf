variable "aws_region" {
  description = "AWS region for application resources."
  type        = string
  default     = "ap-south-1"
}

variable "name_prefix" {
  description = "Short prefix used in AWS resource names."
  type        = string
  default     = "omii"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,10}$", var.name_prefix))
    error_message = "name_prefix must be 2-11 lowercase letters, digits, or hyphens and start with a letter."
  }
}

variable "vpc_cidr" {
  description = "CIDR range for the production VPC."
  type        = string
  default     = "10.40.0.0/16"
}

variable "api_image" {
  description = "Immutable ECR image URI for the FastAPI application."
  type        = string
  default     = "public.ecr.aws/docker/library/python:3.12-slim"
}

variable "web_image" {
  description = "Immutable ECR image URI for the Next.js application."
  type        = string
  default     = "public.ecr.aws/docker/library/node:22-alpine"
}

variable "groq_secret_arn" {
  description = "Secrets Manager ARN containing the Groq API key."
  type        = string
}

variable "groq_query_model" {
  description = "Groq model ID used for query parsing and intent classification."
  type        = string
  default     = "openai/gpt-oss-120b"

  validation {
    condition     = contains(["openai/gpt-oss-120b", "qwen/qwen3.6-27b"], var.groq_query_model)
    error_message = "groq_query_model must be one of the model IDs supported by this application."
  }
}

variable "groq_answer_model" {
  description = "Groq model ID used for grounded answer generation and evaluation."
  type        = string
  default     = "openai/gpt-oss-120b"

  validation {
    condition     = contains(["openai/gpt-oss-120b", "qwen/qwen3.6-27b"], var.groq_answer_model)
    error_message = "groq_answer_model must be one of the model IDs supported by this application."
  }
}

variable "llm_input_usd_per_million_tokens" {
  description = "Current Groq input-token price for the selected models; null disables cost estimates."
  type        = number
  default     = null
  nullable    = true

  validation {
    condition     = var.llm_input_usd_per_million_tokens == null || var.llm_input_usd_per_million_tokens >= 0
    error_message = "The Groq input-token price must be zero or greater."
  }
}

variable "llm_output_usd_per_million_tokens" {
  description = "Current Groq output-token price for the selected models; null disables cost estimates."
  type        = number
  default     = null
  nullable    = true

  validation {
    condition     = var.llm_output_usd_per_million_tokens == null || var.llm_output_usd_per_million_tokens >= 0
    error_message = "The Groq output-token price must be zero or greater."
  }
}

variable "ops_alert_webhook_secret_arn" {
  description = "Secrets Manager ARN containing the HTTPS operations-alert webhook URL."
  type        = string
}

variable "custom_domain_name" {
  description = "Optional custom HTTPS domain. Leave null to use the generated CloudFront hostname."
  type        = string
  default     = null
  nullable    = true
}

variable "cloudfront_acm_certificate_arn" {
  description = "ACM certificate ARN in us-east-1 covering custom_domain_name."
  type        = string
  default     = null
  nullable    = true
}

variable "db_instance_class" {
  description = "RDS PostgreSQL instance class."
  type        = string
  default     = "db.t4g.medium"
}

variable "db_multi_az" {
  description = "Enable RDS Multi-AZ availability."
  type        = bool
  default     = true
}

variable "api_desired_count" {
  description = "Number of API tasks."
  type        = number
  default     = 2
}

variable "web_desired_count" {
  description = "Number of frontend tasks."
  type        = number
  default     = 2
}

variable "worker_desired_count" {
  description = "Number of scheduled ingestion worker tasks. Keep at zero until staging acceptance."
  type        = number
  default     = 0

  validation {
    condition     = var.worker_desired_count >= 0
    error_message = "worker_desired_count must be zero or greater."
  }
}

variable "deploy_services" {
  description = "Create the ECS services after application images have been built and pushed to ECR."
  type        = bool
  default     = false
}

variable "raw_bucket_name" {
  description = "Optional globally unique S3 bucket name for the raw CDSCO PDF archive."
  type        = string
  default     = null
  nullable    = true
}
