mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = { account_id = "123456789012" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::123456789012:role/finops-lab-execution" }
  }
  mock_resource "aws_bedrockagentcore_agent_runtime" {
    defaults = { agent_runtime_arn = "arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/finops_lab-1234567890" }
  }
}

variables {
  aws_region                 = "us-east-1"
  lab_account_id             = "123456789012"
  image_uri                  = "123456789012.dkr.ecr.us-east-1.amazonaws.com/finops-lab:v1"
  invoker_role_arn           = "arn:aws:iam::123456789012:role/finops-lab-invoker"
  execution_role_name        = "finops-lab-execution"
  network_mode               = "PUBLIC"
  acknowledge_public_network = true
}

run "lab_policy" {
  command = apply

  assert {
    condition     = aws_bedrockagentcore_agent_runtime.lab.network_configuration[0].network_mode == "PUBLIC"
    error_message = "Network mode must match the explicit lab opt-in."
  }
  assert {
    condition     = local.repository_arn == "arn:aws:ecr:us-east-1:123456789012:repository/finops-lab"
    error_message = "ECR image pull must be scoped to the image repository."
  }
  assert {
    condition     = jsondecode(aws_bedrockagentcore_resource_policy.runtime.policy).Statement[1].Condition.ArnNotEquals["aws:PrincipalArn"] == var.invoker_role_arn
    error_message = "The resource policy must deny other invoking principals."
  }
}

run "public_network_requires_acknowledgement" {
  command = plan
  variables {
    acknowledge_public_network = false
  }
  expect_failures = [aws_bedrockagentcore_agent_runtime.lab]
}

run "reject_other_account_image" {
  command = plan
  variables {
    image_uri = "999999999999.dkr.ecr.us-east-1.amazonaws.com/finops-lab:v1"
  }
  expect_failures = [aws_bedrockagentcore_agent_runtime.lab]
}

run "reject_wildcard_invoker" {
  command = plan
  variables {
    invoker_role_arn = "arn:aws:iam::123456789012:role/*"
  }
  expect_failures = [aws_bedrockagentcore_agent_runtime.lab]
}

run "vpc_blocked_even_with_inputs" {
  command = plan
  variables {
    network_mode               = "VPC"
    private_subnet_ids         = ["subnet-12345678"]
    private_security_group_ids = ["sg-12345678"]
  }
  expect_failures = [aws_bedrockagentcore_agent_runtime.lab]
}

run "vpc_blocked_without_inputs" {
  command = plan
  variables {
    network_mode = "VPC"
  }
  expect_failures = [aws_bedrockagentcore_agent_runtime.lab]
}

run "public_rejects_private_inputs" {
  command = plan
  variables {
    private_subnet_ids = ["subnet-12345678"]
  }
  expect_failures = [aws_bedrockagentcore_agent_runtime.lab]
}
