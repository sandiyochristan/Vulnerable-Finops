#!/usr/bin/env python3
"""Run registered synthetic security scenarios without opening a listener."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent.parent
SCENARIOS = {
    "payment-stale-approval": {
        "description": "Beneficiary change after payment approval, compared against the DVAP banking lab.",
        "script": "dvap/scenario_control.py",
    },
    "knowledge-user-acl": {
        "description": "Document retrieval with an opt-in user-ACL bypass.",
        "script": "knowledge/scenario.py",
    },
}


def run_scenario(name, compare, allow_vulnerable):
    if name not in SCENARIOS:
        raise ValueError("unknown scenario")
    if compare and not allow_vulnerable:
        raise ValueError("comparison requires --allow-vulnerable")
    with tempfile.TemporaryDirectory(prefix="finops-lab-") as directory:
        output = Path(directory) / "result.json"
        if name == "payment-stale-approval":
            args = ["run", "beneficiary-change-stale-approval", "--mode", "compare" if compare else "secure", "--output", str(output)]
            if compare:
                args.append("--allow-vulnerable")
        else:
            args = ["--output", str(output)]
            if compare:
                args.append("--include-vulnerable")
        command = [sys.executable, str(ROOT / SCENARIOS[name]["script"]), *args]
        process = subprocess.run(command, capture_output=True, text=True, timeout=120, check=False)
        if not output.is_file():
            raise RuntimeError(f"scenario did not produce evidence (exit {process.returncode})")
        result = json.loads(output.read_text(encoding="utf-8"))
        if process.returncode != 0 or result.get("passed") is not True:
            raise RuntimeError(f"scenario reported failure (exit {process.returncode}): {result.get('error', 'failed')}")
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", choices=["list", *SCENARIOS, "all"])
    parser.add_argument("--compare", action="store_true", help="Also run opt-in vulnerable cases")
    parser.add_argument("--allow-vulnerable", action="store_true", help="Explicitly permit synthetic vulnerable cases")
    parser.add_argument("--output", type=Path, help="Write the JSON report")
    args = parser.parse_args()
    if args.scenario == "list":
        report = {"schema_version": 1, "scenarios": [{"id": k, "description": v["description"]} for k, v in SCENARIOS.items()]}
    else:
        names = list(SCENARIOS) if args.scenario == "all" else [args.scenario]
        results = []
        try:
            for name in names:
                results.append({"scenario_id": name, "result": run_scenario(name, args.compare, args.allow_vulnerable)})
            report = {"schema_version": 1, "synthetic_only": True, "passed": True, "results": results, "error": None}
        except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
            report = {"schema_version": 1, "synthetic_only": True, "passed": False, "results": results, "error": str(exc)}
    encoded = json.dumps(report, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded, encoding="utf-8")
    print(encoded, end="")
    return 0 if report.get("passed", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
