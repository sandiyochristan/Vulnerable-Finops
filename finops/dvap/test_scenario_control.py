import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import scenario_control as control

SCENARIO = "beneficiary-change-stale-approval"
ROOT = Path(__file__).resolve().parent


class ScenarioControlTest(unittest.TestCase):
    def test_discovery_exposes_only_executable_scenario(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(control.main(["list"]), 0)
        scenarios = json.loads(output.getvalue())["scenarios"]
        self.assertEqual([item["id"] for item in scenarios], [SCENARIO])

    def test_unsafe_modes_refused_before_execution(self):
        with patch.object(control, "run_mode") as runner:
            for mode in ("vulnerable", "compare"):
                report = control.run_scenario(SCENARIO, mode, False)
                self.assertEqual(report["error"], "vulnerable_opt_in_required")
                self.assertFalse(report["passed"])
                self.assertEqual(report["results"], [])
            runner.assert_not_called()

    def test_unknown_scenario_rejected_before_execution(self):
        with patch.object(control, "run_mode") as runner:
            report = control.run_scenario("not-a-scenario", "secure", False)
            self.assertEqual(report["error"], "unsupported_scenario")
            runner.assert_not_called()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(control.main(["run", "not-a-scenario"]), 1)
        self.assertEqual(json.loads(output.getvalue())["error"], "unsupported_scenario")

    def test_state_is_fresh_and_cleaned_for_each_case(self):
        paths = []
        def fake_run(vulnerable, db_path):
            path = Path(db_path)
            self.assertFalse(path.exists())
            path.write_text("synthetic state", encoding="utf-8")
            paths.append(path)
            return {"passed": True, "vulnerable": vulnerable}
        with patch.object(control, "run_mode", side_effect=fake_run):
            report = control.run_scenario(SCENARIO, "compare", True)
        self.assertTrue(report["passed"])
        self.assertEqual([item["vulnerable"] for item in report["results"]], [False, True])
        self.assertEqual(len(set(paths)), 2)
        self.assertTrue(all(not path.exists() for path in paths))

    def test_case_failure_is_reported(self):
        with patch.object(control, "run_mode", side_effect=RuntimeError("controlled failure")):
            report = control.run_scenario(SCENARIO, "secure", False)
        self.assertFalse(report["passed"])
        self.assertIn("controlled failure", report["error"])

    def test_real_secure_and_opt_in_comparison(self):
        with tempfile.TemporaryDirectory() as temporary:
            evidence = Path(temporary) / "comparison.json"
            base = [sys.executable, str(ROOT / "scenario_control.py"), "run", SCENARIO]
            secure = subprocess.run(base, check=True, capture_output=True, text=True, timeout=60)
            secure_report = json.loads(secure.stdout)
            self.assertTrue(secure_report["passed"])
            self.assertEqual([item["mode"] for item in secure_report["results"]], ["default"])
            self.assertFalse(secure_report["results"][0]["dvap_transfer_called"])
            denied = subprocess.run(base + ["--mode", "compare"], capture_output=True, text=True, timeout=60)
            self.assertNotEqual(denied.returncode, 0)
            self.assertEqual(json.loads(denied.stdout)["error"], "vulnerable_opt_in_required")
            comparison = subprocess.run(base + ["--mode", "compare", "--allow-vulnerable", "--output", str(evidence)], check=True, capture_output=True, text=True, timeout=60)
            report = json.loads(comparison.stdout)
            self.assertEqual(report, json.loads(evidence.read_text(encoding="utf-8")))
            self.assertTrue(report["passed"])
            self.assertEqual(report["results"][0], secure_report["results"][0])
            self.assertTrue(report["results"][1]["dvap_transfer_called"])
            self.assertEqual(report["results"][1]["dvap_transfer_status"], "completed")


if __name__ == "__main__":
    unittest.main()
