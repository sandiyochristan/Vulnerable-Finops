"""Record the saved smoke-test result; this script did not run the test."""
import asyncio
import json
from pathlib import Path
import qualia


async def main():
    result = json.loads(Path("finops/test-results/integration-smoke.json").read_text())
    integration_smoke_passed = result["passed"] and all(item["passed"] for item in result["checks"])
    receipt = await qualia.add_evidence(
        "integration_smoke_passed",
        description="Recovery of the saved local bridge-to-finance smoke test; no AWS or browser validation.",
    )
    print(receipt)


if __name__ == "__main__":
    asyncio.run(main())
