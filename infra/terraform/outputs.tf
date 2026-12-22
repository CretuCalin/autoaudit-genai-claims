output "s3_bucket_name" {
  description = "Name of the S3 bucket holding Phase 0 artifacts and checkpoint offloads."
  value       = aws_s3_bucket.claims_artifacts.bucket
}

output "checkpoints_table_name" {
  description = "DynamoDB table name for LangGraph checkpoints."
  value       = aws_dynamodb_table.langgraph_checkpoints.name
}

output "memory_table_name" {
  description = "DynamoDB table name for claims long-term memory."
  value       = aws_dynamodb_table.claims_long_term_memory.name
}

output "guardrail_id" {
  description = "Amazon Bedrock Guardrail identifier."
  value       = aws_bedrock_guardrail.claims_guardrail.guardrail_id
}

output "guardrail_version" {
  description = "Immutable Amazon Bedrock Guardrail version."
  value       = aws_bedrock_guardrail_version.v1.version
}

output "ecr_repository_urls" {
  description = "Map of service name to ECR repository URL."
  value       = { for name, repo in aws_ecr_repository.services : name => repo.repository_url }
}

output "ecs_cluster_name" {
  description = "ECS cluster name."
  value       = aws_ecs_cluster.main.name
}

output "ecs_cluster_arn" {
  description = "ECS cluster ARN."
  value       = aws_ecs_cluster.main.arn
}

output "ecs_task_execution_role_arn" {
  description = "ARN of the ECS task execution role."
  value       = aws_iam_role.ecs_task_execution_role.arn
}

output "claims_agent_task_role_arn" {
  description = "ARN of the least-privilege claims agent task role."
  value       = aws_iam_role.claims_agent_task_role.arn
}

output "ecs_task_definition_arns" {
  description = "Map of service name to ECS task definition ARN."
  value       = { for name, task in aws_ecs_task_definition.services : name => task.arn }
}

output "ecs_log_group_names" {
  description = "Map of service name to CloudWatch log group name."
  value       = { for name, log_group in aws_cloudwatch_log_group.services : name => log_group.name }
}

output "ecs_services_security_group_id" {
  description = "Security group ID for ECS services when enabled."
  value       = try(aws_security_group.ecs_services[0].id, null)
}
