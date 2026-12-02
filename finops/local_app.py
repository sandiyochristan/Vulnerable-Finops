"""Launch the synthetic finance UI and API together on loopback only.

This is a local demonstration, not an AWS deployment or authentication system.
"""
from pathlib import Path
import sys

from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "backend"))
from app import app  # noqa: E402

app.mount("/", StaticFiles(directory=ROOT / "frontend", html=True), name="local-ui")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000, proxy_headers=False)
