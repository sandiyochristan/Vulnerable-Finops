#!/usr/bin/env python3
"""Record a saved JSON result from the DVAP in-process test."""
import asyncio
import json
import sys

import qualia


async def main():
    with open(sys.argv[1], encoding="utf-8") as stream:
        result = json.load(stream)
    rows = [{"check": item["name"], "passed": item["passed"], "runner": "in-process ASGI"} for item in result["checks"]]
    table = qualia.table("finops-dvap-in-process-checks", title="DVAP in-process checks")
    receipt = await table.write(rows, row_ids=[row["check"] for row in rows])
    print(receipt)


if __name__ == "__main__":
    asyncio.run(main())
