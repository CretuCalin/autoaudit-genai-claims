variable "aws_region" {
  description = "Primary AWS region for project resources."
  type        = string
  default     = "eu-central-1"
}

variable "project_name" {
  description = "Project name used for naming prefixes and tags."
  type        = string
  default     = "autoaudit"
}

variable "env" {
  description = "Deployment environment name."
  type        = string
  default     = "dev"
}

variable "alert_email" {
  description = "Email address receiving AWS Budget alerts."
  type        = string
}

variable "enable_ecs_services" {
  description = "Whether ECS services should run (default false to keep idle cost at $0)."
  type        = bool
  default     = false
}

variable "enable_container_insights" {
  description = "Whether ECS Container Insights is enabled (default false to avoid CloudWatch cost)."
  type        = bool
  default     = false
}

variable "bedrock_embedding_region" {
  description = "Region hosting the Nova Multimodal Embeddings model."
  type        = string
  default     = "us-east-1"
}
