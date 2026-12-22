# ---------------------------------------------------------------------------
# ECR, ECS Fargate skeleton, CloudWatch log groups and service security group
# ---------------------------------------------------------------------------

locals {
  ecs_services = {
    "claims-agent" = {
      port   = 8000
      cpu    = 512
      memory = 1024
    }
    "litellm-proxy" = {
      port   = 4000
      cpu    = 256
      memory = 512
    }
    "mcp-cv-vision" = {
      port   = 8001
      cpu    = 512
      memory = 1024
    }
    "mcp-policy-claims" = {
      port   = 8002
      cpu    = 256
      memory = 512
    }
    "mcp-parts-pricing" = {
      port   = 8003
      cpu    = 256
      memory = 512
    }
  }
}

resource "aws_ecr_repository" "services" {
  for_each             = local.ecs_services
  name                 = each.key
  image_tag_mutability = "MUTABLE"
  force_delete         = true
}

resource "aws_ecr_lifecycle_policy" "services" {
  for_each   = aws_ecr_repository.services
  repository = each.value.name

  policy = jsonencode({
    rules = [
      {
        rulePriority = 1
        description  = "Keep only the last 3 images"
        selection = {
          tagStatus   = "any"
          countType   = "imageCountMoreThan"
          countNumber = 3
        }
        action = {
          type = "expire"
        }
      },
    ]
  })
}

resource "aws_ecs_cluster" "main" {
  name = "${var.project_name}-cluster"

  setting {
    name  = "containerInsights"
    value = var.enable_container_insights ? "enabled" : "disabled"
  }
}

resource "aws_cloudwatch_log_group" "services" {
  for_each          = local.ecs_services
  name              = "/ecs/${var.project_name}/${each.key}"
  retention_in_days = 7
}

resource "aws_ecs_task_definition" "services" {
  for_each = local.ecs_services

  family                   = each.key
  network_mode             = "awsvpc"
  requires_compatibilities = ["FARGATE"]
  cpu                      = tostring(each.value.cpu)
  memory                   = tostring(each.value.memory)
  execution_role_arn       = aws_iam_role.ecs_task_execution_role.arn
  task_role_arn            = aws_iam_role.claims_agent_task_role.arn

  container_definitions = jsonencode([
    {
      name      = each.key
      image     = "${aws_ecr_repository.services[each.key].repository_url}:latest"
      essential = true

      portMappings = [
        {
          containerPort = each.value.port
          hostPort      = each.value.port
          protocol      = "tcp"
        },
      ]

      environment = [
        {
          name  = "SERVICE_NAME"
          value = each.key
        },
        {
          name  = "PORT"
          value = tostring(each.value.port)
        },
        {
          name  = "AWS_REGION"
          value = var.aws_region
        },
        {
          name  = "S3_BUCKET"
          value = aws_s3_bucket.claims_artifacts.bucket
        },
        {
          name  = "DYNAMODB_CHECKPOINTS_TABLE"
          value = aws_dynamodb_table.langgraph_checkpoints.name
        },
        {
          name  = "GUARDRAIL_ID"
          value = aws_bedrock_guardrail.claims_guardrail.guardrail_id
        },
        {
          name  = "GUARDRAIL_VERSION"
          value = aws_bedrock_guardrail_version.v1.version
        },
      ]

      logConfiguration = {
        logDriver = "awslogs"
        options = {
          awslogs-group         = aws_cloudwatch_log_group.services[each.key].name
          awslogs-region        = var.aws_region
          awslogs-stream-prefix = each.key
        }
      }
    },
  ])
}

data "aws_vpc" "default" {
  count   = var.enable_ecs_services ? 1 : 0
  default = true
}

data "aws_subnets" "default" {
  count = var.enable_ecs_services ? 1 : 0

  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.default[0].id]
  }
}

resource "aws_security_group" "ecs_services" {
  count = var.enable_ecs_services ? 1 : 0

  name        = "${local.name_prefix}-ecs-services"
  description = "AutoAudit ECS tasks: outbound HTTPS/DNS and internal service ports only."
  vpc_id      = data.aws_vpc.default[0].id

  dynamic "ingress" {
    for_each = [for service in local.ecs_services : service.port]

    content {
      description = "Internal AutoAudit service port ${ingress.value}"
      from_port   = ingress.value
      to_port     = ingress.value
      protocol    = "tcp"
      self        = true
    }
  }

  egress {
    description = "HTTPS outbound to AWS APIs"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  egress {
    description = "DNS via VPC resolver (UDP)"
    from_port   = 53
    to_port     = 53
    protocol    = "udp"
    cidr_blocks = [data.aws_vpc.default[0].cidr_block]
  }

  egress {
    description = "DNS via VPC resolver (TCP)"
    from_port   = 53
    to_port     = 53
    protocol    = "tcp"
    cidr_blocks = [data.aws_vpc.default[0].cidr_block]
  }
}

resource "aws_ecs_service" "services" {
  for_each = var.enable_ecs_services ? local.ecs_services : {}

  name            = each.key
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.services[each.key].arn
  desired_count   = 1
  launch_type     = "FARGATE"

  network_configuration {
    subnets          = data.aws_subnets.default[0].ids
    security_groups  = [aws_security_group.ecs_services[0].id]
    assign_public_ip = true
  }

  depends_on = [aws_security_group.ecs_services]
}
