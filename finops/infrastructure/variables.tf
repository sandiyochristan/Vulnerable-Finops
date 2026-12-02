variable "aws_region" {
  description = "AWS region with AgentCore Runtime support."
  type        = string
}

variable "lab_account_id" {
  description = "Twelve-digit disposable AWS account ID; the provider refuses other accounts."
  type        = string
  validation {
    condition     = can(regex("^[0-9]{12}$", var.lab_account_id))
    error_message = "lab_account_id must contain exactly twelve digits."
  }
}

variable "image_uri" {
  description = "Prebuilt ARM64 image tag in a private ECR repository in the lab account and region."
  type        = string
}

variable "invoker_role_arn" {
  description = "Specific existing same-account IAM role ARN permitted to invoke the lab runtime."
  type        = string
}

variable "execution_role_name" {
  description = "Name for the new IAM execution role. Use a unique name in the account."
  type        = string
  validation {
    condition     = can(regex("^[A-Za-z0-9+=,.@_-]{1,64}$", var.execution_role_name))
    error_message = "execution_role_name must be a valid IAM role name of at most 64 characters."
  }
}

variable "runtime_name" {
  description = "AgentCore runtime name, unique in the account and region."
  type        = string
  default     = "finops_lab"
  validation {
    condition     = can(regex("^[A-Za-z][A-Za-z0-9_]{0,47}$", var.runtime_name))
    error_message = "runtime_name must start with a letter and contain at most 48 letters, digits or underscores."
  }
}

variable "network_mode" {
  description = "VPC is the fail-closed default; PUBLIC is an explicitly acknowledged lab-only alternative."
  type        = string
  default     = "VPC"
  validation {
    condition     = contains(["VPC", "PUBLIC"], var.network_mode)
    error_message = "network_mode must be VPC or PUBLIC."
  }
}

variable "private_subnet_ids" {
  description = "Existing private subnets in supported AgentCore availability zones, one VPC."
  type        = set(string)
  default     = []
  validation {
    condition     = length(var.private_subnet_ids) <= 16 && alltrue([for id in var.private_subnet_ids : can(regex("^subnet-[0-9a-f]{8}([0-9a-f]{9})?$", id))])
    error_message = "Use at most 16 well-formed subnet IDs."
  }
}

variable "private_security_group_ids" {
  description = "Existing restricted runtime security groups in the subnets' VPC."
  type        = set(string)
  default     = []
  validation {
    condition     = length(var.private_security_group_ids) <= 16 && alltrue([for id in var.private_security_group_ids : can(regex("^sg-[0-9a-f]{8}([0-9a-f]{9})?$", id))])
    error_message = "Use at most 16 well-formed security group IDs."
  }
}

variable "acknowledge_public_network" {
  description = "Must explicitly be true to create this PUBLIC-network lab runtime."
  type        = bool
  default     = false
}
