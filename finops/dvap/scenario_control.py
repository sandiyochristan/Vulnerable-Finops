#!/usr/bin/env python3
"""Local scenario discovery and runner; no HTTP listener or persistent lab state."""
import argparse
import json
from pathlib import Path
import sys
import tempfile

from finance_scenario import run_mode

SCENARIOS = {
    "beneficiary-change-stale-approval": {
        "id": "beneficiary-change-stale-approval",
        "title": "Beneficiary change after approval",
        "description": "Exercise the FinOps payment API and, if the test harness sees simulated execution, a DVAP synthetic transfer.",
        "secure_case": "FinOps default: changed payment returns to draft and is not forwarded by the harness.",
        "vulnerable_case": "Opt-in stale approvals: the old approvals remain and the harness forwards to unauthenticated DVAP.",
        "state": "fresh temporary FinOps database and fresh DVAP process per case",
        "limitations": ["FinOps X-User is spoofable", "DVAP is unauthenticated in both cases", "same-user processes are not a sandbox", "the harness is not a payment integration"],
    }
}


def run_scenario(scenario_id, mode, allow_vulnerable):
    report = {"schema_version": 1, "scenario_id": scenario_id, "mode": mode,
              "synthetic_only": True, "state_reset": "fresh_per_case_and_discarded",
              "transport": "separate child processes with private IPC and ASGI test clients",
              "passed": False, "results": [], "error": None}
    if scenario_id not in SCENARIOS:
        report["error"] = "unsupported_scenario"
        return report
    if mode not in ("secure", "vulnerable", "compare"):
        report["error"] = "unsupported_mode"
        return report
    if mode in ("vulnerable", "compare") and not allow_vulnerable:
        report["error"] = "vulnerable_opt_in_required"
        return report
    cases = {"secure": (False,), "vulnerable": (True,), "compare": (False, True)}[mode]
    try:
        with tempfile.TemporaryDirectory(prefix="finops-dvap-control-") as directory:
            for vulnerable in cases:
                db_path = Path(directory) / ("vulnerable.sqlite" if vulnerable else "secure.sqlite")
                report["results"].append(run_mode(vulnerable, str(db_path)))
        report["passed"] = all(case.get("passed") is True for case in report["results"])
        if not report["passed"]:
            report["error"] = "case_failed"
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("list", help="List implemented scenarios as JSON")
    run = subparsers.add_parser("run", help="Run with fresh, discarded state")
    run.add_argument("scenario_id", help="Scenario ID from the list command")
    run.add_argument("--mode", choices=("secure", "vulnerable", "compare"), default="secure")
    run.add_argument("--allow-vulnerable", action="store_true", help="Opt in to the insecure stale-approval simulation")
    run.add_argument("--output", type=Path, help="Optional JSON evidence path; overwrites the file")
    args = parser.parse_args(argv)
    if args.command == "list":
        print(json.dumps({"schema_version": 1, "scenarios": list(SCENARIOS.values())}, indent=2))
        return 0
    report = run_scenario(args.scenario_id, args.mode, args.allow_vulnerable)
    encoded = json.dumps(report, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded, encoding="utf-8")
    sys.stdout.write(encoded)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
