"""Run the local audit tests and optionally record their result in Qualia."""
import asyncio
from pathlib import Path
import sys
import unittest

import qualia


async def main():
    test_dir = Path(__file__).resolve().parent
    suite = unittest.defaultTestLoader.discover(str(test_dir), pattern="test_*.py")
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    audit_tests_passed = result.wasSuccessful()
    audit_tests_run = result.testsRun
    audit_test_failures = len(result.failures) + len(result.errors)
    for name in ("audit_tests_passed", "audit_tests_run", "audit_test_failures"):
        receipt = await qualia.add_evidence(name, description="Local audit unit/integration test suite result")
        print(name, receipt)
    return 0 if audit_tests_passed else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
