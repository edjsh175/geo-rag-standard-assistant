"""Lightweight MCP (Model Context Protocol) adapter for GeoAI Compliance tools."""

from app.mcp.compliance_mcp_server import (
    EXPOSED_TOOL_NAMES,
    MCP_PROTOCOL_VERSION,
    SERVER_NAME,
    SERVER_VERSION,
    ComplianceMcpServices,
    McpToolError,
    build_fastmcp_server,
    dispatch_mcp_tool,
    handle_jsonrpc_request,
    list_mcp_tools,
    serve_stdio,
)

__all__ = [
    "ComplianceMcpServices",
    "EXPOSED_TOOL_NAMES",
    "MCP_PROTOCOL_VERSION",
    "McpToolError",
    "SERVER_NAME",
    "SERVER_VERSION",
    "build_fastmcp_server",
    "dispatch_mcp_tool",
    "handle_jsonrpc_request",
    "list_mcp_tools",
    "serve_stdio",
]
