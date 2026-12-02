"""Exercise the local stdio MCP server using the official MCP client."""
import importlib.util
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path

import uvicorn
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE.parent / "backend"))


class MCPIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_stdio_client_finance_workflow_and_rejections(self):
        backend_path = HERE.parent / "backend" / "app.py"
        if not backend_path.exists():
            self.skipTest("sibling finance backend is not present")
        spec = importlib.util.spec_from_file_location("mcp_test_finance_backend", backend_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as temp:
            app = module.create_app(db_path=str(Path(temp) / "test.db"), allow_stale=False)
            started = threading.Event()

            async def monitored_app(scope, receive, send):
                async def monitor(message):
                    if message["type"] == "lifespan.startup.complete":
                        started.set()
                    await send(message)
                await app(scope, receive, monitor)

            sock = socket.socket()
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", 0))
            sock.listen(128)
            port = sock.getsockname()[1]
            backend = uvicorn.Server(uvicorn.Config(monitored_app, log_level="error", proxy_headers=False))
            thread = threading.Thread(target=backend.run, kwargs={"sockets": [sock]}, daemon=True)
            thread.start()
            try:
                self.assertTrue(started.wait(10), "backend failed to start")
                async def use_actor(actor, operations):
                    params = StdioServerParameters(command=sys.executable,
                        args=[str(HERE / "mcp_demo.py"), "--actor", actor, "--backend-port", str(port)])
                    async with stdio_client(params) as (read, write):
                        async with ClientSession(read, write) as session:
                            await session.initialize()
                            return await operations(session)

                async def alice(session):
                    listed = await session.list_tools()
                    self.assertEqual({tool.name for tool in listed.tools}, {
                        "demo_status", "list_payments", "get_payment", "create_payment", "update_payment",
                        "submit_payment", "approve_payment", "execute_payment", "list_audit"})
                    status = await session.call_tool("demo_status", {})
                    self.assertFalse(status.isError)
                    self.assertEqual(status.structuredContent["actor"], "alice")
                    for name, args in [
                        ("list_payments", {"actor": "admin"}),
                        ("create_payment", {"payment": {"beneficiary": "A", "amount_cents": True, "currency": "USD"}}),
                        ("create_payment", {"payment": {"beneficiary": "A", "amount_cents": 1, "currency": "USD", "creator": "admin"}}),
                        ("get_payment", {"payment_id": "../audit"}),
                        ("update_payment", {"payment_id": 1, "payment": {}}),
                        ("unknown_tool", {}),
                    ]:
                        result = await session.call_tool(name, args)
                        self.assertTrue(result.isError, (name, args, result))
                    created = await session.call_tool("create_payment", {"payment": {
                        "beneficiary": "Example", "amount_cents": 1234, "currency": "USD"}})
                    self.assertFalse(created.isError, created)
                    payment_id = created.structuredContent["data"]["id"]
                    self.assertEqual(created.structuredContent["data"]["creator"], "alice")
                    submitted = await session.call_tool("submit_payment", {"payment_id": payment_id})
                    self.assertFalse(submitted.isError, submitted)
                    forbidden = await session.call_tool("approve_payment", {"payment_id": payment_id})
                    self.assertTrue(forbidden.isError)
                    return payment_id

                payment_id = await use_actor("alice", alice)
                for actor, action in [("bob", "approve_payment"), ("carol", "approve_payment"), ("dave", "execute_payment")]:
                    async def operation(session, action=action):
                        result = await session.call_tool(action, {"payment_id": payment_id})
                        self.assertFalse(result.isError, result)
                        return result.structuredContent["data"]
                    payment = await use_actor(actor, operation)
                self.assertEqual(payment["status"], "executed")
            finally:
                backend.should_exit = True
                thread.join(timeout=10)
                sock.close()
                self.assertFalse(thread.is_alive(), "backend failed to stop")


if __name__ == "__main__":
    unittest.main()
