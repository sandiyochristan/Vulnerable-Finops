"""Create and submit one synthetic payment; approvals are not automatic."""
import argparse
import json

from orchestrator import LoopbackBackend, Workflow


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000, help="Local finance API port")
    args = parser.parse_args()
    flow = Workflow(LoopbackBackend(args.port), "alice")
    request_agent = flow.delegate(flow.root, "request_agent", {"create", "submit", "read"})
    payment_agent = flow.delegate(request_agent, "payment_agent", {"create", "submit"})
    review_agent = flow.delegate(flow.root, "review_agent", {"read"})
    draft = flow.call(payment_agent, "create", payment={"beneficiary": "Example supplier", "amount_cents": 1234, "currency": "USD", "memo": "Synthetic demo"})
    flow.call(payment_agent, "submit", payment_id=draft["id"])
    review = flow.call(review_agent, "read", payment_id=draft["id"])
    print(json.dumps({"payment_id": review["id"], "status": review["status"],
                      "message": "Awaiting explicit human approval; no approval or execution was attempted.",
                      "trace": flow.trace}, indent=2))


if __name__ == "__main__":
    main()
