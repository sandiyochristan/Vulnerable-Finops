"""AWS AgentCore HTTP entrypoint. Finance tools are disabled by default."""
import os

from routing import runtime_route
from server import make_app

mode = os.environ.get("FINOPS_RUNTIME_MODE", "disabled")
if mode == "disabled":
    app = make_app(runtime_route)
elif mode == "assertion_prototype":
    from secure_bridge import bridge_from_environment
    bridge = bridge_from_environment(os.environ)
    app = make_app(bridge.route, authenticated=True)
else:
    raise ValueError("Unknown FINOPS_RUNTIME_MODE")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8080, proxy_headers=False)
