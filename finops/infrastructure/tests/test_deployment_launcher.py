import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


LAUNCHER = Path(__file__).resolve().parents[1] / "deployment_launcher.py"
BASE = ["--environment", "lab-dev", "--account-id", "123456789012", "--region", "us-east-1"]


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.marker = self.directory / "calls"
        self.env = os.environ.copy()
        self.env["PATH"] = str(self.directory)
        self.env["CALL_MARKER"] = str(self.marker)
        for name in ("terraform", "docker"):
            self.make_executable(name, 'echo "$0 $*" >> "$CALL_MARKER"\nexit 98\n')
        self.make_executable("aws", 'echo "aws $*" >> "$CALL_MARKER"\nprintf \'%s\\n\' \'{"Account":"123456789012"}\'\n')

    def make_executable(self, name, body):
        target = self.directory / name
        target.write_text("#!/bin/sh\n" + body)
        target.chmod(0o755)

    def run_launcher(self, action, extra=(), base=BASE):
        return subprocess.run(
            [sys.executable, str(LAUNCHER), action, *base, *extra],
            capture_output=True, text=True, env=self.env, timeout=10,
        )

    def test_dry_run_is_blocked_without_cloud_calls(self):
        result = self.run_launcher("dry-run")
        self.assertEqual(result.returncode, 2)
        self.assertIn("credentials and caller account not checked", result.stdout)
        self.assertFalse(self.marker.exists())

    def test_read_only_sts_matches_and_no_other_command_runs(self):
        result = self.run_launcher("dry-run", ["--verify-aws"])
        self.assertEqual(result.returncode, 2)
        self.assertIn("caller account matches", result.stdout)
        self.assertEqual(self.marker.read_text().count("\n"), 1)
        self.assertIn("sts get-caller-identity", self.marker.read_text())

    def test_mismatched_account_is_reported_and_no_other_command_runs(self):
        self.make_executable("aws", 'echo "aws" >> "$CALL_MARKER"\nprintf \'%s\\n\' \'{"Account":"999999999999"}\'\n')
        result = self.run_launcher("dry-run", ["--verify-aws"])
        self.assertEqual(result.returncode, 2)
        self.assertIn("does not match", result.stdout)
        self.assertEqual(self.marker.read_text(), "aws\n")

    def test_missing_and_failed_credentials_fail_closed(self):
        (self.directory / "aws").unlink()
        missing = self.run_launcher("dry-run", ["--verify-aws"])
        self.assertEqual(missing.returncode, 2)
        self.assertIn("AWS CLI is unavailable", missing.stdout)
        self.make_executable("aws", "exit 1\n")
        failed = self.run_launcher("dry-run", ["--verify-aws"])
        self.assertEqual(failed.returncode, 2)
        self.assertIn("STS check failed", failed.stdout)
        self.assertFalse(self.marker.exists())

    def test_deploy_refuses_before_external_commands(self):
        result = self.run_launcher("deploy", ["--image-uri", "123456789012.dkr.ecr.us-east-1.amazonaws.com/app:v1"])
        self.assertEqual(result.returncode, 2)
        self.assertIn("No image build", result.stdout)
        self.assertFalse(self.marker.exists())

    def test_teardown_requires_exact_target_and_stays_disabled(self):
        missing = self.run_launcher("teardown")
        self.assertEqual(missing.returncode, 2)
        self.assertIn("requires --confirm", missing.stderr)
        wrong = self.run_launcher("teardown", ["--confirm", "DELETE:lab-dev:999999999999"])
        self.assertEqual(wrong.returncode, 2)
        self.assertIn("requires --confirm", wrong.stderr)
        matched = self.run_launcher("teardown", ["--confirm", "DELETE:lab-dev:123456789012"])
        self.assertEqual(matched.returncode, 2)
        self.assertIn("Teardown automation is disabled", matched.stdout)
        self.assertFalse(self.marker.exists())

    def test_rejects_wrong_account_image_and_latest_tag(self):
        for image in ("999999999999.dkr.ecr.us-east-1.amazonaws.com/app:v1", "123456789012.dkr.ecr.us-east-1.amazonaws.com/app:latest"):
            with self.subTest(image=image):
                result = self.run_launcher("deploy", ["--image-uri", image])
                self.assertEqual(result.returncode, 2)
                self.assertIn("ERROR", result.stderr)
        self.assertFalse(self.marker.exists())

    def test_missing_target_and_invalid_values_never_run_tools(self):
        cases = [[], ["--environment", "production", "--account-id", "123456789012", "--region", "us-east-1"],
                 ["--environment", "lab", "--account-id", "123", "--region", "us-east-1"],
                 ["--environment", "lab", "--account-id", "123456789012", "--region", "not a region"]]
        for base in cases:
            with self.subTest(base=base):
                result = self.run_launcher("dry-run", ["--verify-aws"], base)
                self.assertEqual(result.returncode, 2)
                self.assertIn("error", result.stderr.lower())
        self.assertFalse(self.marker.exists())

    def test_dry_run_ignores_aws_error_details(self):
        self.make_executable("aws", "echo secret-error-token >&2\nexit 1\n")
        result = self.run_launcher("dry-run", ["--verify-aws"])
        self.assertNotIn("secret-error-token", result.stdout + result.stderr)
        self.assertIn("STS check failed", result.stdout)


if __name__ == "__main__":
    unittest.main()
