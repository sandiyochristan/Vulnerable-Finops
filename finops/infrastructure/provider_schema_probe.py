#!/usr/bin/env python3
"""Inspect AgentCore runtime control fields in terraform providers schema -json."""

import json
import sys


TARGETS = {
    "registry.terraform.io/hashicorp/aws": "aws_bedrockagentcore_agent_runtime",
    "registry.terraform.io/hashicorp/awscc": "awscc_bedrockagentcore_runtime",
}
KEYWORDS = ("mmds", "metadata_configuration", "require_service_s3_endpoint")


def matching_fields(value, path=""):
    matches = []
    if isinstance(value, dict):
        for key, child in value.items():
            child_path = f"{path}.{key}" if path else key
            if any(keyword in key.lower() for keyword in KEYWORDS):
                matches.append((child_path, child))
            matches.extend(matching_fields(child, child_path))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            matches.extend(matching_fields(child, f"{path}[{index}]"))
    return matches


def main():
    schema = json.load(sys.stdin)["provider_schemas"]
    for provider, resource in TARGETS.items():
        item = schema[provider]["resource_schemas"][resource]["block"]
        print(f"{provider}: {resource}")
        print("Top-level attributes:", ", ".join(sorted(item.get("attributes", {}))))
        print("Top-level blocks:", ", ".join(sorted(item.get("block_types", {}))))
        matches = matching_fields(item)
        if not matches:
            print("Matching control fields: none")
        else:
            for path, definition in matches:
                print(f"Matching control field: {path}: {json.dumps(definition, sort_keys=True)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
