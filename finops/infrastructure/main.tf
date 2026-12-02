terraform {
  required_version = ">= 1.5.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "= 6.47.0"
    }
  }
}

provider "aws" {
  region              = var.aws_region
  allowed_account_ids = [var.lab_account_id]
}

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
  partition  = data.aws_partition.current.partition
  account_id = data.aws_caller_identity.current.account_id
  # The lab deliberately supports only a same-account, same-region private ECR tag.
  registry_prefix = "${var.lab_account_id}.dkr.ecr.${var.aws_region}.amazonaws.com/"
  repository      = split(":", trimprefix(var.image_uri, local.registry_prefix))[0]
  repository_arn  = "arn:${local.partition}:ecr:${var.aws_region}:${local.account_id}:repository/${local.repository}"
  logs_prefix     = "arn:${local.partition}:logs:${var.aws_region}:${local.account_id}:log-group:/aws/bedrock-agentcore/runtimes/${var.runtime_name}-*"
}

resource "aws_iam_role" "runtime" {
  name = var.execution_role_name
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "bedrock-agentcore.amazonaws.com" }
      Action    = "sts:AssumeRole"
      Condition = {
        StringEquals = { "aws:SourceAccount" = local.account_id }
        ArnLike      = { "aws:SourceArn" = "arn:${local.partition}:bedrock-agentcore:${var.aws_region}:${local.account_id}:*" }
      }
    }]
  })
}

resource "aws_iam_role_policy" "runtime" {
  name = "agentcore-lab-runtime"
  role = aws_iam_role.runtime.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Sid = "RegistryToken", Effect = "Allow", Action = ["ecr:GetAuthorizationToken"], Resource = "*" },
      { Sid = "ImagePull", Effect = "Allow", Action = ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"], Resource = local.repository_arn },
      { Sid = "LogGroup", Effect = "Allow", Action = ["logs:CreateLogGroup", "logs:DescribeLogStreams", "logs:PutResourcePolicy"], Resource = local.logs_prefix },
      { Sid = "LogStreams", Effect = "Allow", Action = ["logs:CreateLogStream", "logs:PutLogEvents"], Resource = "${local.logs_prefix}:log-stream:*" },
      { Sid = "DescribeLogs", Effect = "Allow", Action = ["logs:DescribeLogGroups"], Resource = "arn:${local.partition}:logs:${var.aws_region}:${local.account_id}:log-group:*" },
      { Sid = "Trace", Effect = "Allow", Action = ["xray:PutTraceSegments", "xray:PutTelemetryRecords", "xray:GetSamplingRules", "xray:GetSamplingTargets"], Resource = "*" },
      { Sid = "Metrics", Effect = "Allow", Action = ["cloudwatch:PutMetricData"], Resource = "*", Condition = { StringEquals = { "cloudwatch:namespace" = "bedrock-agentcore" } } }
    ]
  })
}

resource "aws_bedrockagentcore_agent_runtime" "lab" {
  agent_runtime_name = var.runtime_name
  role_arn           = aws_iam_role.runtime.arn
  description        = "Disposable FinOps lab runtime; finance backend disabled"

  agent_runtime_artifact {
    container_configuration {
      container_uri = var.image_uri
    }
  }
  network_configuration {
    network_mode = var.network_mode
    dynamic "network_mode_config" {
      for_each = var.network_mode == "VPC" ? [1] : []
      content {
        subnets         = var.private_subnet_ids
        security_groups = var.private_security_group_ids
      }
    }
  }
  protocol_configuration {
    server_protocol = "HTTP"
  }

  lifecycle {
    precondition {
      condition     = var.network_mode != "PUBLIC" || var.acknowledge_public_network
      error_message = "PUBLIC networking has unrestricted egress; explicitly acknowledge its lab-only use."
    }
    precondition {
      condition     = var.network_mode != "VPC" || (length(var.private_subnet_ids) > 0 && length(var.private_security_group_ids) > 0)
      error_message = "VPC mode requires private subnets and restricted security groups."
    }
    precondition {
      condition     = var.network_mode != "PUBLIC" || (length(var.private_subnet_ids) == 0 && length(var.private_security_group_ids) == 0)
      error_message = "PUBLIC mode must not be combined with private network inputs."
    }
    # No operator override: see README before enabling VPC deployments.
    precondition {
      condition     = var.network_mode != "VPC"
      error_message = "VPC deployment is disabled: provider 6.47.0 cannot enforce MMDSv2 or control legacy service-managed S3 egress, and supplied network isolation is unverified."
    }
    precondition {
      condition     = startswith(var.image_uri, local.registry_prefix) && can(regex("^[a-z0-9]+([._/-][a-z0-9]+)*:[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$", trimprefix(var.image_uri, local.registry_prefix)))
      error_message = "image_uri must be a tagged private ECR image in the selected account and region."
    }
    precondition {
      condition     = startswith(var.invoker_role_arn, "arn:${local.partition}:iam::${local.account_id}:role/") && !can(regex("[?*]", var.invoker_role_arn))
      error_message = "invoker_role_arn must be a specific IAM role in the lab account."
    }
  }
  depends_on = [aws_iam_role_policy.runtime]
}

# Explicit deny protects against unrelated broad identity-based Invoke permissions.
# The policy is installed after runtime creation; see README for the creation window.
resource "aws_bedrockagentcore_resource_policy" "runtime" {
  resource_arn = aws_bedrockagentcore_agent_runtime.lab.agent_runtime_arn
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "AllowLabInvoker"
        Effect    = "Allow"
        Principal = { AWS = var.invoker_role_arn }
        Action    = "bedrock-agentcore:InvokeAgentRuntime"
        Resource  = aws_bedrockagentcore_agent_runtime.lab.agent_runtime_arn
      },
      {
        Sid       = "DenyOtherInvokers"
        Effect    = "Deny"
        Principal = { AWS = "*" }
        Action    = "bedrock-agentcore:InvokeAgentRuntime"
        Resource  = aws_bedrockagentcore_agent_runtime.lab.agent_runtime_arn
        Condition = { ArnNotEquals = { "aws:PrincipalArn" = var.invoker_role_arn } }
      }
    ]
  })
}
