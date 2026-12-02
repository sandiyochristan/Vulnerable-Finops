import json
from pathlib import Path
import subprocess
import sys
import unittest


PROBE = Path(__file__).resolve().parents[1] / "provider_schema_probe.py"


def provider_schema(aws_block, awscc_block):
    return {"provider_schemas": {
        "registry.terraform.io/hashicorp/aws": {
            "resource_schemas": {"aws_bedrockagentcore_agent_runtime": {"block": aws_block}}
        },
        "registry.terraform.io/hashicorp/awscc": {
            "resource_schemas": {"awscc_bedrockagentcore_runtime": {"block": awscc_block}}
        },
    }}


class SchemaProbeTests(unittest.TestCase):
    def run_probe(self, schema):
        return subprocess.run(
            [sys.executable, str(PROBE)], input=json.dumps(schema), text=True,
            capture_output=True, timeout=10,
        )

    def test_finds_nested_controls_and_reports_computed_status(self):
        aws = {"block_types": {"network": {"block": {"attributes": {
            "require_service_s3_endpoint": {"type": "bool", "computed": True}
        }}}}}
        awscc = {"attributes": {"network_configuration": {"type": ["object", {
            "metadata_configuration": ["object", {"require_mmdsv2": "bool"}]
        }]}}}
        result = self.run_probe(provider_schema(aws, awscc))
        self.assertEqual(result.returncode, 0)
        self.assertIn('"computed": true', result.stdout)
        self.assertIn("require_service_s3_endpoint", result.stdout)
        self.assertIn("metadata_configuration", result.stdout)
        self.assertIn("require_mmdsv2", result.stdout)

    def test_reports_missing_controls_in_both_providers(self):
        result = self.run_probe(provider_schema({"attributes": {}}, {"attributes": {}}))
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.count("Matching control fields: none"), 2)

    def test_fails_when_provider_schema_is_missing(self):
        result = self.run_probe({"provider_schemas": {}})
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
