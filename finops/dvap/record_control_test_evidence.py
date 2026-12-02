#!/usr/bin/env python3
"""Record checks from a saved verbose unittest log without rerunning the tests."""
import asyncio
from pathlib import Path
import re
import sys
import uuid

import qualia


async def main():
    text = Path(sys.argv[1]).read_text(encoding="utf-8")
    checks = re.findall(r"^(test_\w+) \([^\n]+\) \.\.\. (ok|FAIL|ERROR|skipped.*)$", text, re.MULTILINE)
    if not checks:
        raise ValueError("No verbose unittest results found")
    run_id = uuid.uuid4().hex
    rows = [{"check": name, "outcome": outcome} for name, outcome in checks]
    table = qualia.table("finops-dvap-control-tests", title="DVAP scenario control tests")
    receipt = await table.write(rows, row_ids=[f"{run_id}:{row['check']}" for row in rows])
    print(receipt)


if __name__ == "__main__":
    asyncio.run(main())
