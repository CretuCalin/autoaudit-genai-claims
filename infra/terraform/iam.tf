# ---------------------------------------------------------------------------
# IAM — ECS task execution role and least-privilege task role
# ---------------------------------------------------------------------------

data "aws_iam_policy_document" "ecs_tasks_assume_role" {
  statement {
    sid     = "EcsTasksAssumeRole"
    effect  = "Allow"
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "ecs_task_execution_role" {
  name               = "${local.name_prefix}-ecs-task-execution-role"
  description        = "ECS task execution role for ECR image pulls and CloudWatch Logs."
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume_role.json
}

resource "aws_iam_role_policy_attachment" "ecs_task_execution_role" {
  role       = aws_iam_role.ecs_task_execution_role.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

resource "aws_iam_role" "claims_agent_task_role" {
  name               = "${local.name_prefix}-claims-agent-task-role"
  description        = "Least-privilege runtime role for AutoAudit ECS tasks."
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume_role.json
}

locals {
  # Resolved in Step 1.1; update these if the region/model selection changes.
  bedrock_inference_profile_ids = [
    "eu.amazon.nova-2-lite-v1:0",
    "eu.amazon.nova-pro-v1:0",
    "global.anthropic.claude-haiku-5-5",
    "global.anthropic.claude-sonnet-5-5",
  ]

  bedrock_inference_profile_arns = [
    for model_id in local.bedrock_inference_profile_ids :
    "arn:aws:bedrock:${var.aws_region}:${data.aws_caller_identity.current.account_id}:inference-profile/${model_id}"
  ]

  bedrock_foundation_model_arns = concat(
    [
      for region in ["eu-north-1", "eu-central-1", "eu-south-1", "eu-south-2", "eu-west-1", "eu-west-3"] :
      "arn:aws:bedrock:${region}::foundation-model/amazon.nova-2-lite-v1:0"
    ],
    [
      for region in ["eu-north-1", "eu-central-1", "eu-west-1", "eu-west-3"] :
      "arn:aws:bedrock:${region}::foundation-model/amazon.nova-pro-v1:0"
    ],
    [
      "arn:aws:bedrock:::foundation-model/anthropic.claude-haiku-5-5",
      "arn:aws:bedrock:${var.aws_region}::foundation-model/anthropic.claude-haiku-5-5",
      "arn:aws:bedrock:::foundation-model/anthropic.claude-sonnet-5-5",
      "arn:aws:bedrock:${var.aws_region}::foundation-model/anthropic.claude-sonnet-5-5",
      "arn:aws:bedrock:${var.aws_region}::foundation-model/cohere.rerank-v3-5:0",
      "arn:aws:bedrock:${var.bedrock_embedding_region}::foundation-model/amazon.nova-2-multimodal-embeddings-v1:0",
    ],
  )
}

data "aws_iam_policy_document" "claims_agent_task" {
  statement {
    sid       = "S3ArtifactsList"
    effect    = "Allow"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.claims_artifacts.arn]
  }

  statement {
    sid       = "S3ArtifactsReadWrite"
    effect    = "Allow"
    actions   = ["s3:GetObject", "s3:PutObject"]
    resources = ["${aws_s3_bucket.claims_artifacts.arn}/*"]
  }

  statement {
    sid    = "DynamoDBClaimsTables"
    effect = "Allow"
    actions = [
      "dynamodb:GetItem",
      "dynamodb:PutItem",
      "dynamodb:UpdateItem",
      "dynamodb:DeleteItem",
      "dynamodb:Query",
      "dynamodb:BatchWriteItem",
    ]
    resources = [
      aws_dynamodb_table.langgraph_checkpoints.arn,
      aws_dynamodb_table.claims_long_term_memory.arn,
    ]
  }

  statement {
    sid    = "BedrockModelsAndGuardrail"
    effect = "Allow"
    actions = [
      "bedrock:InvokeModel",
      "bedrock:InvokeModelWithResponseStream",
      "bedrock:ApplyGuardrail",
      "bedrock:Rerank",
    ]
    resources = concat(
      local.bedrock_inference_profile_arns,
      local.bedrock_foundation_model_arns,
      [aws_bedrock_guardrail.claims_guardrail.guardrail_arn],
    )
  }

  statement {
    sid       = "CloudWatchClaimsMetrics"
    effect    = "Allow"
    actions   = ["cloudwatch:PutMetricData"]
    resources = ["*"]

    condition {
      test     = "StringEquals"
      variable = "cloudwatch:namespace"
      values   = ["AutoAudit/Claims"]
    }
  }
}

resource "aws_iam_role_policy" "claims_agent_task" {
  name   = "${local.name_prefix}-claims-agent-task-policy"
  role   = aws_iam_role.claims_agent_task_role.id
  policy = data.aws_iam_policy_document.claims_agent_task.json
}
