"""Local stdio MCP finance tools with one synthetic, startup-fixed actor.

Never expose this process through an untrusted MCP host or deploy it to AWS.
"""
import argparse
import asyncio
from functools import partial

import anyio
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from mcp.types import CallToolResult, TextContent, Tool

from routing import DemoBackend, demo_route

PAYMENT_PROPERTIES = {
    "beneficiary": {"type": "string", "minLength": 1, "maxLength": 200},
    "amount_cents": {"type": "integer", "minimum": 1, "maximum": 1_000_000_000_000},
    "currency": {"type": "string", "pattern": "^[A-Z]{3}$"},
    "memo": {"type": "string", "maxLength": 500},
}
ID = {"type": "integer", "minimum": 1, "maximum": 2**63 - 1}


def schema(properties=None, required=None):
    return {"type": "object", "properties": properties or {}, "required": required or [], "additionalProperties": False}


def payment_schema(required):
    return {**schema(PAYMENT_PROPERTIES, required), "minProperties": 1}


TOOLS = [
    Tool(name="demo_status", description="Identify the fixed synthetic demo actor; no authentication is provided.", inputSchema=schema()),
    Tool(name="list_payments", description="List synthetic payments.", inputSchema=schema()),
    Tool(name="get_payment", description="Read a synthetic payment.", inputSchema=schema({"payment_id": ID}, ["payment_id"])),
    Tool(name="create_payment", description="Create a synthetic draft; mutates the local database.", inputSchema=schema(
        {"payment": payment_schema(["beneficiary", "amount_cents", "currency"])}, ["payment"])),
    Tool(name="update_payment", description="Change a synthetic draft; mutates the local database.", inputSchema=schema(
        {"payment_id": ID, "payment": payment_schema([])}, ["payment_id", "payment"])),
    *[Tool(name=f"{action}_payment", description=f"{action.title()} a synthetic payment; mutates the local database.",
           inputSchema=schema({"payment_id": ID}, ["payment_id"])) for action in ("submit", "approve", "execute")],
    Tool(name="list_audit", description="Read the synthetic audit log, restricted to the local admin actor.", inputSchema=schema()),
]
ALLOWED = {tool.name for tool in TOOLS}


def make_server(backend):
    server = Server("finops-local-demo")

    @server.list_tools()
    async def list_tools():
        return TOOLS

    @server.call_tool(validate_input=True)
    async def call_tool(name, arguments):
        if name not in ALLOWED:
            return CallToolResult(content=[TextContent(type="text", text="Unknown tool")], isError=True)
        if name == "demo_status":
            return {"mode": "local_demo", "actor": backend.actor, "warning": "Synthetic actor; no authentication."}
        status, result = await asyncio.to_thread(partial(demo_route, {"action": name, **arguments}, backend))
        if status != 200:
            return CallToolResult(content=[TextContent(type="text", text=f"Tool failed: {result['error']} (status {status})")], isError=True)
        return result

    return server


async def serve(backend):
    server = make_server(backend)
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--actor", required=True, choices=["alice", "bob", "carol", "dave", "admin"])
    parser.add_argument("--backend-port", type=int, default=8000)
    args = parser.parse_args()
    backend = DemoBackend(args.actor, args.backend_port)
    anyio.run(serve, backend)


if __name__ == "__main__":
    main()
