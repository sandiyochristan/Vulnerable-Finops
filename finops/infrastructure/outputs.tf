output "runtime_arn" {
  description = "ARN to use with InvokeAgentRuntime."
  value       = aws_bedrockagentcore_agent_runtime.lab.agent_runtime_arn
}

output "default_endpoint_arn" {
  description = "ARN of the automatically created DEFAULT endpoint."
  value       = "${aws_bedrockagentcore_agent_runtime.lab.agent_runtime_arn}/runtime-endpoint/DEFAULT"
}

output "execution_role_arn" {
  description = "Role assumed by AgentCore for this lab runtime."
  value       = aws_iam_role.runtime.arn
}

output "invoker_identity_policy" {
  description = "Least-scope same-account identity policy for an administrator to attach to the selected invoker role after apply."
  value = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Action = "bedrock-agentcore:InvokeAgentRuntime"
      Resource = [
        aws_bedrockagentcore_agent_runtime.lab.agent_runtime_arn,
        "${aws_bedrockagentcore_agent_runtime.lab.agent_runtime_arn}/runtime-endpoint/DEFAULT"
      ]
    }]
  })
}
