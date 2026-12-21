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
