"""Lightweight MCP Server adapter (`geoai-compliance-mcp`) exposing 5 read-only
geospatial compliance tools over standard JSON-RPC 2.0 stdio (zero extra dependencies)
with an optional `mcp.server.fastmcp.FastMCP` bridge when the `mcp` package is installed.

Exposed read-only tools (reusing ToolRegistry schemas & backend safety boundaries):
1. `list_applicable_standards`  (KNOWLEDGE_RETRIEVAL -> StandardApplicabilityService)
2. `retrieve_kb`                (KNOWLEDGE_RETRIEVAL -> RetrievalPort)
3. `query_geospatial_data`      (SPATIAL_DATA        -> GeoQueryCompiler + GeoQueryExecutor)
4. `create_buffer`              (SPATIAL_COMPLIANCE  -> SpatialService.create_buffer)
5. `spatial_overlay`            (SPATIAL_COMPLIANCE  -> SpatialService.overlay)
"""

from __future__ import annotations

import asyncio
import copy
import json
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from app.services.agent.tools import ToolRegistry, build_default_tool_registry
from app.services.geosql import GeoQueryCompiler, GeoQueryExecutor, GeoQueryPlan
from app.services.rag.contracts import RetrievalQuery, StandardScopeConstraint
from app.services.standard_applicability import StandardApplicabilityService

SERVER_NAME = "geoai-compliance-mcp"
SERVER_VERSION = "0.1.0"
MCP_PROTOCOL_VERSION = "2024-11-05"

EXPOSED_TOOL_NAMES: tuple[str, ...] = (
    "list_applicable_standards",
    "retrieve_kb",
    "query_geospatial_data",
    "create_buffer",
    "spatial_overlay",
)


class McpToolError(ValueError):
    """Raised when an MCP tool call violates tool whitelist, schema, or safety bounds."""

    def __init__(self, message: str, *, code: str = "INVALID_PARAMS") -> None:
        super().__init__(message)
        self.code = code


@dataclass
class ComplianceMcpServices:
    """Dependency container for MCP tool dispatch; lazily constructs real services if omitted."""

    registry: ToolRegistry = field(default_factory=build_default_tool_registry)
    applicability_service: Any | None = None
    retrieval_port: Any | None = None
    spatial_service: Any | None = None
    geosql_compiler: Any | None = None
    geosql_executor: Any | None = None

    def get_applicability_service(self) -> Any:
        if self.applicability_service is None:
            self.applicability_service = StandardApplicabilityService()
        return self.applicability_service

    def get_geosql_compiler(self) -> Any:
        if self.geosql_compiler is None:
            self.geosql_compiler = GeoQueryCompiler()
        return self.geosql_compiler

    def get_geosql_executor(self) -> Any:
        if self.geosql_executor is None:
            self.geosql_executor = GeoQueryExecutor()
        return self.geosql_executor

    def get_spatial_service(self) -> Any:
        if self.spatial_service is None:
            from app.services.spatial_service import SpatialService

            self.spatial_service = SpatialService()
        return self.spatial_service

    def get_retrieval_port(self) -> Any:
        if self.retrieval_port is None:
            from app.services.rag.postgres_adapter import PostgresRetrievalAdapter

            self.retrieval_port = PostgresRetrievalAdapter()
        return self.retrieval_port


def _build_tool_input_schema(tool_name: str, registry: ToolRegistry) -> dict[str, Any]:
    """Derive MCP JSON Schema from ToolRegistry, extending stateless scope args where needed."""
    spec = registry.get(tool_name)
    schema = copy.deepcopy(dict(spec.input_schema))
    props = schema.setdefault("properties", {})
    required = list(schema.get("required") or [])

    if tool_name == "list_applicable_standards":
        props["adcode"] = {
            "type": "string",
            "minLength": 1,
            "description": "Target administrative division code (e.g. '510116' for Shuangliu District).",
        }
        props["region_name"] = {
            "type": "string",
            "minLength": 1,
            "description": "Human-readable administrative region name (e.g. '成都市双流区').",
        }
        props["relation"] = {
            "type": "string",
            "enum": ["covers", "intersects"],
            "default": "covers",
            "description": "Spatial applicability predicate (default 'covers').",
        }
        if "adcode" not in required:
            required.append("adcode")
        schema["required"] = required
    elif tool_name == "retrieve_kb":
        props["adcode"] = {
            "type": "string",
            "description": "Optional administrative division code to enforce spatial standard applicability filtering.",
        }
        props["region_name"] = {
            "type": "string",
            "description": "Optional administrative region name paired with adcode.",
        }
        props["top_k"] = {
            "type": "integer",
            "minimum": 1,
            "maximum": 30,
            "default": 8,
            "description": "Maximum number of policy chunks to retrieve.",
        }
        schema["required"] = required

    return schema


def list_mcp_tools(registry: ToolRegistry | None = None) -> list[dict[str, Any]]:
    """Return MCP `tools/list` definitions for the 5 read-only compliance tools."""
    active_registry = registry or build_default_tool_registry()
    tools: list[dict[str, Any]] = []
    for name in EXPOSED_TOOL_NAMES:
        spec = active_registry.get(name)
        if spec.side_effect:
            raise RuntimeError(f"Refusing to expose side-effect tool '{name}' via read-only MCP server")
        tools.append(
            {
                "name": spec.name,
                "description": spec.description,
                "inputSchema": _build_tool_input_schema(name, active_registry),
                "annotations": {
                    "readOnlyHint": True,
                    "destructiveHint": False,
                    "idempotentHint": True,
                    "openWorldHint": False,
                    "domain": spec.domain.value if spec.domain is not None else None,
                    "provider": spec.provider,
                },
            }
        )
    return tools


async def dispatch_mcp_tool(
    name: str,
    arguments: Mapping[str, Any] | None = None,
    *,
    services: ComplianceMcpServices | None = None,
) -> dict[str, Any]:
    """Validate and route a single MCP read-only tool invocation."""
    if name not in EXPOSED_TOOL_NAMES:
        raise McpToolError(
            f"Tool '{name}' is not exposed by {SERVER_NAME} (read-only allowlist: {', '.join(EXPOSED_TOOL_NAMES)})",
            code="TOOL_NOT_ALLOWED",
        )

    svc = services or ComplianceMcpServices()
    args = dict(arguments or {})

    if name == "list_applicable_standards":
        return await _handle_list_applicable_standards(args, svc)
    if name == "retrieve_kb":
        return await _handle_retrieve_kb(args, svc)
    if name == "query_geospatial_data":
        return await _handle_query_geospatial_data(args, svc)
    if name == "create_buffer":
        return await _handle_create_buffer(args, svc)
    if name == "spatial_overlay":
        return await _handle_spatial_overlay(args, svc)

    raise McpToolError(f"Unsupported tool: {name}", code="TOOL_NOT_ALLOWED")


async def _handle_list_applicable_standards(
    args: dict[str, Any],
    svc: ComplianceMcpServices,
) -> dict[str, Any]:
    adcode = str(args.get("adcode") or "").strip()
    if not adcode:
        raise McpToolError("list_applicable_standards requires a non-empty 'adcode'", code="MISSING_SCOPE")
    region_name = str(args.get("region_name") or adcode).strip()
    relation = str(args.get("relation") or "covers").strip()
    if relation not in {"covers", "intersects"}:
        raise McpToolError("relation must be 'covers' or 'intersects'", code="INVALID_PARAMS")

    registry_payload = {
        k: args[k]
        for k in ("query", "limit", "cursor")
        if k in args and args[k] is not None
    }
    try:
        validated = svc.registry.validate("list_applicable_standards", registry_payload)
    except ValueError as exc:
        raise McpToolError(str(exc), code="INVALID_PARAMS") from exc

    scope = StandardScopeConstraint(adcode=adcode, region_name=region_name, relation=relation)
    result = await svc.get_applicability_service().list_applicable_standards(
        scope=scope,
        query=validated.get("query"),
        limit=int(validated.get("limit", 50)),
        cursor=validated.get("cursor"),
    )
    return {
        "tool": "list_applicable_standards",
        "scope": {"adcode": scope.adcode, "region_name": scope.region_name, "relation": scope.relation},
        **dict(result),
    }


async def _handle_retrieve_kb(
    args: dict[str, Any],
    svc: ComplianceMcpServices,
) -> dict[str, Any]:
    try:
        validated = svc.registry.validate("retrieve_kb", {"query": args.get("query")})
    except ValueError as exc:
        raise McpToolError(str(exc), code="INVALID_PARAMS") from exc

    top_k = int(args.get("top_k", 8))
    if top_k < 1 or top_k > 30:
        raise McpToolError("top_k must be between 1 and 30", code="INVALID_PARAMS")

    adcode = str(args.get("adcode") or "").strip()
    scope: StandardScopeConstraint | None = None
    if adcode:
        region_name = str(args.get("region_name") or adcode).strip()
        scope = StandardScopeConstraint(adcode=adcode, region_name=region_name)

    retrieval_result = await svc.get_retrieval_port().retrieve(
        RetrievalQuery(
            query_text=str(validated["query"]).strip(),
            top_k=top_k,
            standard_scope=scope,
        )
    )
    candidates = []
    for item in getattr(retrieval_result, "candidates", ()):
        if isinstance(item, Mapping):
            candidates.append(dict(item))
        else:
            raw_meta = getattr(item, "metadata", None)
            meta = raw_meta if isinstance(raw_meta, Mapping) else {}
            item_text = getattr(item, "text", None)
            candidates.append(
                {
                    "chunk_id": getattr(item, "chunk_id", None),
                    "standard_code": meta.get("standard_code") or getattr(item, "standard_code", None),
                    "document_name": (
                        meta.get("document_name")
                        or getattr(item, "title", None)
                        or getattr(item, "document_name", None)
                    ),
                    "header_path": (
                        meta.get("header_path")
                        or meta.get("section_path")
                        or getattr(item, "header_path", None)
                    ),
                    "content": item_text if item_text is not None else getattr(item, "content", None),
                    "score": getattr(item, "score", None),
                }
            )
    return {
        "tool": "retrieve_kb",
        "query": validated["query"],
        "scope": (
            {"adcode": scope.adcode, "region_name": scope.region_name}
            if scope is not None
            else None
        ),
        "candidate_count": len(candidates),
        "candidates": candidates,
    }


async def _handle_query_geospatial_data(
    args: dict[str, Any],
    svc: ComplianceMcpServices,
) -> dict[str, Any]:
    try:
        plan = GeoQueryPlan.model_validate(args)
        compiled = svc.get_geosql_compiler().compile(plan)
    except Exception as exc:
        raise McpToolError(f"GeoQueryPlan rejected: {exc}", code="GEOSQL_VALIDATION_ERROR") from exc

    rows = await svc.get_geosql_executor().execute(compiled)
    geometries: list[dict[str, Any]] = []
    row_facts: list[dict[str, Any]] = []
    for raw_row in rows:
        row = dict(raw_row)
        geom = row.pop("geometry", None)
        if isinstance(geom, Mapping):
            geometries.append(dict(geom))
        row_facts.append(row)

    payload: dict[str, Any] = {
        "tool": "query_geospatial_data",
        "operation": plan.operation,
        "target_table": plan.target_table,
        "row_count": len(rows),
        "rows": row_facts,
    }
    if geometries:
        payload["geojson"] = (
            geometries[0]
            if len(geometries) == 1
            else {"type": "GeometryCollection", "geometries": geometries}
        )
    return payload


async def _handle_create_buffer(
    args: dict[str, Any],
    svc: ComplianceMcpServices,
) -> dict[str, Any]:
    try:
        validated = svc.registry.validate("create_buffer", args)
    except ValueError as exc:
        raise McpToolError(str(exc), code="INVALID_PARAMS") from exc

    distance_m = float(validated["distance_m"])
    spatial_service = svc.get_spatial_service()
    if validated.get("geometry") is not None:
        buffer_output = await spatial_service.create_buffer(
            geometry=validated["geometry"],
            distance_m=distance_m,
        )
    else:
        buffer_output = await spatial_service.create_buffer(
            center=list(validated["center"]),
            distance=distance_m,
        )

    if isinstance(buffer_output, Mapping) and "geometry" in buffer_output and "type" not in buffer_output:
        result = dict(buffer_output)
        result.setdefault("operation", "buffer")
        result.setdefault("distance_m", distance_m)
    else:
        result = {
            "operation": "buffer",
            "geometry": buffer_output,
            "distance_m": distance_m,
        }
    if validated.get("source_evidence_id"):
        result["source_evidence_id"] = validated["source_evidence_id"]
    return {"tool": "create_buffer", **result}


async def _handle_spatial_overlay(
    args: dict[str, Any],
    svc: ComplianceMcpServices,
) -> dict[str, Any]:
    try:
        validated = svc.registry.validate("spatial_overlay", args)
    except ValueError as exc:
        raise McpToolError(str(exc), code="INVALID_PARAMS") from exc

    result = await svc.get_spatial_service().overlay(
        left=validated["left"],
        right=validated["right"],
        operation=str(validated["operation"]),
    )
    return {"tool": "spatial_overlay", **dict(result)}


def _jsonrpc_result(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_error(req_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


async def handle_jsonrpc_request(
    request: Mapping[str, Any],
    *,
    services: ComplianceMcpServices | None = None,
) -> dict[str, Any] | None:
    """Process one MCP JSON-RPC 2.0 request/notification message."""
    if not isinstance(request, Mapping) or request.get("jsonrpc") != "2.0":
        return _jsonrpc_error(None, -32600, "Invalid Request: expected jsonrpc='2.0'")

    method = request.get("method")
    req_id = request.get("id")
    params = request.get("params") or {}
    is_notification = "id" not in request

    if not isinstance(method, str) or not method:
        return None if is_notification else _jsonrpc_error(req_id, -32600, "Invalid Request: missing method")

    if method == "notifications/initialized":
        return None

    if method == "initialize":
        return _jsonrpc_result(
            req_id,
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        )

    if method == "ping":
        return _jsonrpc_result(req_id, {})

    svc = services or ComplianceMcpServices()

    if method == "tools/list":
        return _jsonrpc_result(req_id, {"tools": list_mcp_tools(svc.registry)})

    if method == "tools/call":
        if not isinstance(params, Mapping):
            return _jsonrpc_error(req_id, -32602, "Invalid params: expected object")
        tool_name = params.get("name")
        tool_args = params.get("arguments")
        if not isinstance(tool_name, str) or not tool_name:
            return _jsonrpc_error(req_id, -32602, "Invalid params: missing tool name")
        if tool_args is not None and not isinstance(tool_args, Mapping):
            return _jsonrpc_error(req_id, -32602, "Invalid params: arguments must be an object")

        try:
            output = await dispatch_mcp_tool(tool_name, tool_args or {}, services=svc)
        except McpToolError as exc:
            error_payload = {"error": str(exc), "code": exc.code}
            return _jsonrpc_result(
                req_id,
                {
                    "content": [{"type": "text", "text": json.dumps(error_payload, ensure_ascii=False)}],
                    "structuredContent": error_payload,
                    "isError": True,
                },
            )
        except Exception as exc:
            error_payload = {"error": str(exc), "code": "INTERNAL_ERROR"}
            return _jsonrpc_result(
                req_id,
                {
                    "content": [{"type": "text", "text": json.dumps(error_payload, ensure_ascii=False)}],
                    "structuredContent": error_payload,
                    "isError": True,
                },
            )

        return _jsonrpc_result(
            req_id,
            {
                "content": [{"type": "text", "text": json.dumps(output, ensure_ascii=False, default=str)}],
                "structuredContent": output,
                "isError": False,
            },
        )

    if is_notification:
        return None
    return _jsonrpc_error(req_id, -32601, f"Method not found: {method}")


def build_fastmcp_server(*, services: ComplianceMcpServices | None = None) -> Any:
    """Optional bridge to `mcp.server.fastmcp.FastMCP` when the `mcp` package is installed."""
    try:
        from mcp.server.fastmcp import FastMCP  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "Optional 'mcp' package is not installed. Use `serve_stdio()` or "
            "`handle_jsonrpc_request()` for zero-dependency JSON-RPC 2.0 MCP stdio support."
        ) from exc

    svc = services or ComplianceMcpServices()
    mcp = FastMCP(SERVER_NAME)

    @mcp.tool(name="list_applicable_standards")
    async def _tool_list_applicable_standards(
        adcode: str,
        region_name: str | None = None,
        query: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
        relation: str = "covers",
    ) -> dict[str, Any]:
        return await dispatch_mcp_tool(
            "list_applicable_standards",
            {
                "adcode": adcode,
                "region_name": region_name or adcode,
                "query": query,
                "limit": limit,
                "cursor": cursor,
                "relation": relation,
            },
            services=svc,
        )

    @mcp.tool(name="retrieve_kb")
    async def _tool_retrieve_kb(
        query: str,
        adcode: str | None = None,
        region_name: str | None = None,
        top_k: int = 8,
    ) -> dict[str, Any]:
        return await dispatch_mcp_tool(
            "retrieve_kb",
            {"query": query, "adcode": adcode, "region_name": region_name, "top_k": top_k},
            services=svc,
        )

    @mcp.tool(name="query_geospatial_data")
    async def _tool_query_geospatial_data(plan: dict[str, Any]) -> dict[str, Any]:
        return await dispatch_mcp_tool("query_geospatial_data", plan, services=svc)

    @mcp.tool(name="create_buffer")
    async def _tool_create_buffer(
        distance_m: float,
        center: list[float] | None = None,
        geometry: dict[str, Any] | None = None,
        source_evidence_id: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"distance_m": distance_m}
        if center is not None:
            payload["center"] = center
        if geometry is not None:
            payload["geometry"] = geometry
        if source_evidence_id is not None:
            payload["source_evidence_id"] = source_evidence_id
        return await dispatch_mcp_tool("create_buffer", payload, services=svc)

    @mcp.tool(name="spatial_overlay")
    async def _tool_spatial_overlay(
        left: dict[str, Any],
        right: dict[str, Any],
        operation: str,
    ) -> dict[str, Any]:
        return await dispatch_mcp_tool(
            "spatial_overlay",
            {"left": left, "right": right, "operation": operation},
            services=svc,
        )

    return mcp


async def serve_stdio(*, services: ComplianceMcpServices | None = None) -> None:
    """Run line-delimited JSON-RPC 2.0 MCP server on stdin/stdout."""
    svc = services or ComplianceMcpServices()
    loop = asyncio.get_running_loop()

    while True:
        line = await loop.run_in_executor(None, sys.stdin.readline)
        if not line:
            break
        raw = line.strip()
        if not raw:
            continue
        try:
            message = json.loads(raw)
        except json.JSONDecodeError as exc:
            resp = _jsonrpc_error(None, -32700, f"Parse error: {exc}")
        else:
            resp = await handle_jsonrpc_request(message, services=svc)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False, default=str) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    asyncio.run(serve_stdio())
