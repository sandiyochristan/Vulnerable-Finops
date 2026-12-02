#!/usr/bin/env python3
"""Run the same lab checks in-process, without opening a network port."""
import importlib.util
from pathlib import Path

from fastapi.testclient import TestClient
import test_lab

source = Path(__file__).parent / "upstream" / "ai-banking-platform" / "app.py"
spec = importlib.util.spec_from_file_location("dvap_banking_lab", source)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
client = TestClient(module.app)


def request(path, data=None):
    response = client.get(path) if data is None else client.post(path, json=data)
    return response.status_code, response.json()


if __name__ == "__main__":
    raise SystemExit(test_lab.main(request))
