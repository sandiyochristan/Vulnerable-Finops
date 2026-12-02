"""Optional Bedrock planner; synthetic lab data only, AWS charges may apply."""
import argparse
import json
import sys

from orchestrator import LoopbackBackend, OrchestrationError, Workflow
from planner import BedrockConverseProvider, ProposalError, confirmation_code, execute_confirmed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-id", required=True, help="Enabled Bedrock Converse model or inference profile")
    parser.add_argument("--region", required=True, help="AWS region")
    parser.add_argument("--port", type=int, default=8000, help="Local finance backend port")
    parser.add_argument("--request", required=True, help="Synthetic request only; sent to AWS")
    args = parser.parse_args()
    flow = Workflow(LoopbackBackend(args.port), "alice")
    try:
        proposal = BedrockConverseProvider(args.model_id, args.region).propose(args.request)
    except Exception:
        print("Planner call failed or returned an invalid proposal; no finance actions were taken.", file=sys.stderr)
        return 1
    print("Review the exact proposal and synthetic requester before confirming:")
    print(json.dumps({"requester": flow.requester, "correlation_id": flow.correlation_id,
                      "proposal": proposal.data}, indent=2, ensure_ascii=True, sort_keys=True))
    print(f"Target: http://127.0.0.1:{args.port}/api/payments; confirmation cannot approve or execute payments.")
    expected = "APPROVE " + confirmation_code(flow, proposal)
    try:
        confirmation = input(f"Type {expected} to proceed, or anything else to cancel: ")
    except EOFError:
        confirmation = ""
    if confirmation != expected:
        print("Cancelled; no finance actions were taken.")
        return 0
    try:
        result = execute_confirmed(flow, proposal, confirmation)
    except (ProposalError, OrchestrationError) as exc:
        print(f"Finance operation failed: {exc}. Inspect backend state before retrying.", file=sys.stderr)
        return 1
    print(json.dumps({"payment_id": result["id"], "status": result["status"], "trace": flow.trace}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
