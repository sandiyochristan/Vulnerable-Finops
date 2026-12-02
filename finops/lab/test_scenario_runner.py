import unittest
from unittest.mock import patch

import scenario_runner


class ScenarioRunnerTests(unittest.TestCase):
    def test_vulnerable_comparison_requires_opt_in(self):
        with patch.object(scenario_runner.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "requires --allow-vulnerable"):
                scenario_runner.run_scenario("payment-stale-approval", True, False)
            run.assert_not_called()

    def test_unknown_scenario_is_rejected(self):
        with patch.object(scenario_runner.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "unknown scenario"):
                scenario_runner.run_scenario("unregistered", False, False)
            run.assert_not_called()

    def test_registered_scenarios_use_fixed_paths(self):
        self.assertEqual(set(scenario_runner.SCENARIOS), {"payment-stale-approval", "knowledge-user-acl"})
        for info in scenario_runner.SCENARIOS.values():
            self.assertTrue((scenario_runner.ROOT / info["script"]).is_file())


if __name__ == "__main__":
    unittest.main()
