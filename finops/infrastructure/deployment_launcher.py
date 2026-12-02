#!/usr/bin/env python3
"""Read-only deployment preflight for the FinOps AgentCore lab.

Deployment and teardown are intentionally unavailable until the documented
security blockers are resolved in code and independently verified.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys


ACCOUNT = re.compile(r"^[0-9]{12}$")
REGION = re.compile(r"^[a-z]{2}(?:-gov)?-[a-z]+-[0-9]+$")
ENVIRONMENT = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
IMAGE_SUFFIX = re.compile(r"^[a-z0-9]+(?:[._/-][a-z0-9]+)*:[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")


def parse_arguments():
    parser = argparse.ArgumentParser(
        description="Read-only preflight; deployment and teardown are blocked."
    )
    parser.add_argument("action", choices=("dry-run", "deploy", "teardown"))
    parser.add_argument("--environment", required=True, help="Explicit disposable lab environment name")
    parser.add_argument("--account-id", required=True, help="Expected 12-digit dedicated lab account")
    parser.add_argument("--region", required=True, help="Target AWS region")
    parser.add_argument("--image-uri", help="Version-tagged same-account, same-region private ECR image")
    parser.add_argument("--verify-aws", action="store_true", help="Dry-run only: read caller account with STS")
    parser.add_argument("--confirm", help="Teardown confirmation: DELETE:<environment>:<account-id>")
    return parser.parse_args()


def validate_inputs(args):
    if not ACCOUNT.fullmatch(args.account_id):
        return "Account ID must contain exactly 12 digits."
    if not REGION.fullmatch(args.region):
        return "Region must be an AWS region such as us-east-1."
    if not ENVIRONMENT.fullmatch(args.environment) or args.environment in {"prod", "production"}:
        return "Environment must be a non-production lab name: lowercase letters, digits, and hyphens."
    if args.verify_aws and args.action != "dry-run":
        return "--verify-aws is available only for dry-run."
    if args.image_uri:
        prefix = f"{args.account_id}.dkr.ecr.{args.region}.amazonaws.com/"
        if not args.image_uri.startswith(prefix) or not IMAGE_SUFFIX.fullmatch(args.image_uri[len(prefix):]):
            return "Image URI must be a tagged private ECR image in the target account and region."
        if args.image_uri.rsplit(":", 1)[1].lower() == "latest":
            return "Choose a versioned image tag rather than latest."
    if args.action == "teardown" and args.confirm != f"DELETE:{args.environment}:{args.account_id}":
        return "Teardown requires --confirm DELETE:<environment>:<account-id>; teardown remains blocked."
    return None


def check_caller_account(expected, region):
    aws = shutil.which("aws")
    if aws is None:
        return False, "AWS CLI is unavailable; caller account and credentials are unverified."
    env = os.environ.copy()
    env.update({"AWS_EC2_METADATA_DISABLED": "true", "AWS_PAGER": ""})
    try:
        result = subprocess.run(
            [aws, "sts", "get-caller-identity", "--region", region, "--output", "json", "--no-cli-pager"],
            capture_output=True, text=True, timeout=20, env=env, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False, "STS check could not complete; caller account and credentials are unverified."
    if result.returncode != 0:
        return False, "STS check failed; caller account and credentials are unverified."
    try:
        actual = json.loads(result.stdout)["Account"]
    except (ValueError, KeyError, TypeError):
        return False, "STS returned an invalid response; caller account is unverified."
    if actual != expected:
        return False, "STS caller account does not match the requested lab account."
    return True, "STS caller account matches the requested account; dedication and permissions are not proven."


def print_blockers():
    print("BLOCKED: private VPC deployment is disabled by Terraform; network isolation is unverified.")
    print("BLOCKED: the pinned provider cannot enforce runtime MMDSv2 or legacy managed-S3 behavior.")
    print("BLOCKED: production identity, downstream authorization, image validation and cloud tests are incomplete.")
    print("No image build, registry push, Terraform apply, invocation, or resource deletion was performed.")
    print("If eventually deployed, Runtime compute, VPC endpoints, ECR, logs and data transfer may incur charges.")
    print("Rates depend on region and usage; see https://aws.amazon.com/bedrock/agentcore/pricing/.")
    print("Read finops/infrastructure/DEPLOYMENT.md for prerequisites, costs, and manual teardown guidance.")


def main():
    args = parse_arguments()
    error = validate_inputs(args)
    if error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2
    if args.action != "dry-run":
        if args.action == "teardown":
            print("Teardown automation is disabled, even with a matching confirmation.")
        print_blockers()
        return 2

    print(f"Target: environment={args.environment} account={args.account_id} region={args.region}")
    print("The environment name and account ID do not prove this is a dedicated lab account.")
    for tool in ("terraform", "aws", "docker"):
        print(f"{tool}: {'available' if shutil.which(tool) else 'missing'}")
    if args.image_uri:
        print("Image URI has an acceptable shape; image existence, immutability and architecture are unverified.")
    else:
        print("Image URI not supplied; no image will be built or pushed.")
    if args.verify_aws:
        _, message = check_caller_account(args.account_id, args.region)
        print(message)
    else:
        print("AWS credentials and caller account not checked; use --verify-aws for a read-only STS check.")
    print_blockers()
    return 2


if __name__ == "__main__":
    sys.exit(main())
