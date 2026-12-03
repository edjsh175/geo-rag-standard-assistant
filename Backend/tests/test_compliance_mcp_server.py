"""Unit tests for the lightweight `geoai-compliance-mcp` server adapter."""

from __future__ import annotations

from datetime import datetime
from dataclasses import dataclass
from typing import Any

import pytest

from app.mcp.compliance_mcp_server import (
    EXPOSED_TOOL_NAMES,
    MCP_PROTOCOL_VERSION,
    SERVER_NAME,
    ComplianceMcpServices,
    McpToolError,
    dispatch_mcp_tool,
    handle_jsonrpc_request,
    list_mcp_tools,
)
from app.models.search_models import DocumentResult
from app.services.rag.contracts import RetrievalCandidate, RetrievalResult
from app.services.rag.postgres_adapter import PostgresRetrievalAdapter


class _StubApplicabilityService:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def list_applicable_standards(
        self,
        *,
        scope: Any,
        query: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        self.calls.append({"scope": scope, "query": query, "limit": limit, "cursor": cursor})
        items = [{"standard_code": "GWY-593", "title": "公路安全保护条例（国务院令第593号）"}]
        if scope.adcode in {"510100", "510116"}:
            items.append(
                {
                    "standard_code": "DB5101-RIVER-2016",
                    "title": "成都市《中华人民共和国河道管理条例》实施办法",
                }
            )
        return {"items": items, "eligible_count": len(items), "unresolved_count": 0, "has_more": False}


@dataclass
class _StubCandidate:
    chunk_id: str
    standard_code: str
    document_name: str
    header_path: str
    content: str
    score: float


@dataclass
class _StubRetrievalResult:
    candidates: tuple[_StubCandidate, ...]


class _StubRetrievalPort:
    def __init__(self) -> None:
        self.queries: list[Any] = []

    async def retrieve(self, query: Any) -> _StubRetrievalResult:
        self.queries.append(query)
        return _StubRetrievalResult(
            candidates=(
                _StubCandidate(
                    chunk_id="c-1",
                    standard_code="GWY-593",
                    document_name="公路安全保护条例（国务院令第593号）",
                    header_path="第二章 > 第十一条",
                    content="属于高速公路的，公路建筑控制区的范围不少于30米。",
                    score=0.92,
                ),
            )
        )


class _StubGeoQueryExecutor:
    def __init__(self) -> None:
        self.compiled_queries: list[Any] = []

    async def execute(self, compiled: Any) -> list[dict[str, Any]]:
        self.compiled_queries.append(compiled)
        return [
            {
                "adcode": "510116",
                "region_name": "成都市双流区",
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[103.8, 30.4], [104.12, 30.4], [104.12, 30.65], [103.8, 30.65], [103.8, 30.4]]],
                },
            }
        ]


class _StubSpatialService:
    async def create_buffer(self, **kwargs: Any) -> dict[str, Any]:
        distance = kwargs.get("distance_m") or kwargs.get("distance")
        return {
            "operation": "buffer",
            "distance_m": distance,
            "area_m2": 2827.43,
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[103.9, 30.5], [103.91, 30.5], [103.91, 30.51], [103.9, 30.51], [103.9, 30.5]]],
            },
        }

    async def overlay(self, *, left: Any, right: Any, operation: str) -> dict[str, Any]:
        return {
            "operation": operation,
            "intersects": True,
            "area_m2": 412.5,
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[103.9, 30.5], [103.905, 30.5], [103.905, 30.505], [103.9, 30.505], [103.9, 30.5]]],
            },
        }


def _make_services() -> ComplianceMcpServices:
    return ComplianceMcpServices(
        applicability_service=_StubApplicabilityService(),
        retrieval_port=_StubRetrievalPort(),
        spatial_service=_StubSpatialService(),
        geosql_executor=_StubGeoQueryExecutor(),
    )


def test_list_mcp_tools_exposes_exact_five_readonly_tools() -> None:
    tools = list_mcp_tools()
    names = tuple(item["name"] for item in tools)
    assert names == EXPOSED_TOOL_NAMES
    for tool in tools:
        assert tool["annotations"]["readOnlyHint"] is True
        assert tool["annotations"]["destructiveHint"] is False
        assert tool["annotations"]["domain"] in {
            "knowledge_retrieval",
            "spatial_data",
            "spatial_compliance",
        }
        assert isinstance(tool["inputSchema"], dict)
        assert "properties" in tool["inputSchema"]


@pytest.mark.asyncio
async def test_dispatch_list_applicable_standards_and_cross_city_isolation() -> None:
    svc = _make_services()
    res_sl = await dispatch_mcp_tool(
        "list_applicable_standards",
        {"adcode": "510116", "region_name": "成都市双流区", "query": "河道"},
        services=svc,
    )
    assert res_sl["scope"]["adcode"] == "510116"
    assert any(i["standard_code"] == "DB5101-RIVER-2016" for i in res_sl["items"])

    res_my = await dispatch_mcp_tool(
        "list_applicable_standards",
        {"adcode": "510700", "region_name": "绵阳市", "query": "河道"},
        services=svc,
    )
    assert all(i["standard_code"] != "DB5101-RIVER-2016" for i in res_my["items"])

    with pytest.raises(McpToolError, match="adcode"):
        await dispatch_mcp_tool("list_applicable_standards", {"query": "公路"}, services=svc)


@pytest.mark.asyncio
async def test_dispatch_retrieve_kb_with_optional_scope() -> None:
    svc = _make_services()
    res = await dispatch_mcp_tool(
        "retrieve_kb",
        {"query": "高速公路建筑控制区退距", "adcode": "510116", "region_name": "成都市双流区", "top_k": 5},
        services=svc,
    )
    assert res["tool"] == "retrieve_kb"
    assert res["candidate_count"] == 1
    assert res["candidates"][0]["standard_code"] == "GWY-593"
    assert res["scope"]["adcode"] == "510116"


@pytest.mark.asyncio
async def test_dispatch_query_geospatial_data_enforces_geosql_compiler_boundary() -> None:
    svc = _make_services()
    valid_plan = {
        "operation": "select",
        "target_table": "spatial_regions",
        "select_fields": ["adcode", "region_name", "geometry"],
        "filters": [{"field": "adcode", "operator": "eq", "value": "510116"}],
        "limit": 5,
    }
    res = await dispatch_mcp_tool("query_geospatial_data", valid_plan, services=svc)
    assert res["row_count"] == 1
    assert res["rows"][0]["adcode"] == "510116"
    assert res["geojson"]["type"] == "Polygon"

    # Reject unknown table / arbitrary SQL attempt
    with pytest.raises(McpToolError, match="GeoQueryPlan rejected"):
        await dispatch_mcp_tool(
            "query_geospatial_data",
            {
                "operation": "select",
                "target_table": "users; DROP TABLE policy_chunks;--",
                "select_fields": ["id"],
            },
            services=svc,
        )


@pytest.mark.asyncio
async def test_dispatch_create_buffer_and_spatial_overlay() -> None:
    svc = _make_services()
    buf = await dispatch_mcp_tool(
        "create_buffer",
        {"center": [103.92, 30.57], "distance_m": 30.0, "source_evidence_id": "ev-gwy593-11"},
        services=svc,
    )
    assert buf["tool"] == "create_buffer"
    assert buf["distance_m"] == 30.0
    assert buf["source_evidence_id"] == "ev-gwy593-11"
    assert buf["geometry"]["type"] == "Polygon"

    ov = await dispatch_mcp_tool(
        "spatial_overlay",
        {
            "left": {"geometry": {"type": "Point", "coordinates": [103.92, 30.57]}},
            "right": {"region": {"adcode": "510116"}},
            "operation": "intersection",
        },
        services=svc,
    )
    assert ov["tool"] == "spatial_overlay"
    assert ov["operation"] == "intersection"
    assert ov["intersects"] is True


@pytest.mark.asyncio
async def test_dispatch_rejects_unexposed_and_side_effect_tools() -> None:
    svc = _make_services()
    with pytest.raises(McpToolError, match="not exposed"):
        await dispatch_mcp_tool("select_region", {"adcode": "510116"}, services=svc)
    with pytest.raises(McpToolError, match="not exposed"):
        await dispatch_mcp_tool("import_vector_dataset", {"file_ref": "x.geojson"}, services=svc)


@pytest.mark.asyncio
async def test_jsonrpc_protocol_initialize_list_call_and_errors() -> None:
    svc = _make_services()

    init_resp = await handle_jsonrpc_request({"jsonrpc": "2.0", "id": 1, "method": "initialize"}, services=svc)
    assert init_resp is not None
    assert init_resp["result"]["protocolVersion"] == MCP_PROTOCOL_VERSION
    assert init_resp["result"]["serverInfo"]["name"] == SERVER_NAME

    notif_resp = await handle_jsonrpc_request({"jsonrpc": "2.0", "method": "notifications/initialized"}, services=svc)
    assert notif_resp is None

    list_resp = await handle_jsonrpc_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, services=svc)
    assert list_resp is not None
    assert len(list_resp["result"]["tools"]) == 5

    call_resp = await handle_jsonrpc_request(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "create_buffer", "arguments": {"center": [103.92, 30.57], "distance_m": 30}},
        },
        services=svc,
    )
    assert call_resp is not None
    assert call_resp["result"]["isError"] is False
    assert call_resp["result"]["structuredContent"]["distance_m"] == 30.0

    err_call = await handle_jsonrpc_request(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "select_region", "arguments": {"adcode": "510116"}},
        },
        services=svc,
    )
    assert err_call is not None
    assert err_call["result"]["isError"] is True
    assert err_call["result"]["structuredContent"]["code"] == "TOOL_NOT_ALLOWED"

    unknown = await handle_jsonrpc_request({"jsonrpc": "2.0", "id": 5, "method": "resources/list"}, services=svc)
    assert unknown is not None
    assert unknown["error"]["code"] == -32601


def test_default_services_initializes_real_postgres_retrieval_adapter() -> None:
    svc = ComplianceMcpServices()
    port = svc.get_retrieval_port()
    assert isinstance(port, PostgresRetrievalAdapter)


@pytest.mark.asyncio
async def test_retrieve_kb_formats_real_retrieval_candidate_contract() -> None:
    doc_policy = DocumentResult(
        id="chunk-593-11",
        title="公路安全保护条例（国务院令第593号）",
        content="属于高速公路的，公路建筑控制区的范围从公路用地外缘起向外的距离标准不少于30米。",
        similarity=0.91,
        final_rank_score=0.94,
        score_kind="rerank",
        metadata={
            "chunk_id": "chunk-593-11",
            "standard_code": "GWY-593",
            "document_name": "公路安全保护条例（国务院令第593号）",
            "header_path": "第二章 > 第十一条",
            "match_type": "hybrid",
        },
        file_type="pdf",
        file_size=1024,
        upload_time=datetime.now(),
    )
    doc_uploaded = DocumentResult(
        id="doc-u1",
        title="双流区选址补充说明",
        content="补充退距要求见第三节。",
        similarity=0.82,
        metadata={
            "chunk_id": "u-chunk-1",
            "document_id": "doc-u1",
            "section_path": "第三节 > 退距控制",
            "match_type": "uploaded_vector",
        },
        file_type="md",
        file_size=512,
        upload_time=datetime.now(),
    )
    real_candidates = (
        RetrievalCandidate.from_document_result(doc_policy),
        RetrievalCandidate.from_document_result(doc_uploaded),
    )

    class _RealContractRetrievalPort:
        async def retrieve(self, query: Any) -> RetrievalResult:
            return RetrievalResult(candidates=real_candidates, embedding_available=True)

    svc = ComplianceMcpServices(retrieval_port=_RealContractRetrievalPort())
    res = await dispatch_mcp_tool(
        "retrieve_kb",
        {"query": "高速公路建筑控制区", "adcode": "510116", "top_k": 5},
        services=svc,
    )
    assert res["candidate_count"] == 2
    first, second = res["candidates"]
    assert first == {
        "chunk_id": "chunk-593-11",
        "standard_code": "GWY-593",
        "document_name": "公路安全保护条例（国务院令第593号）",
        "header_path": "第二章 > 第十一条",
        "content": "属于高速公路的，公路建筑控制区的范围从公路用地外缘起向外的距离标准不少于30米。",
        "score": 0.94,
    }
    assert second["document_name"] == "双流区选址补充说明"
    assert second["header_path"] == "第三节 > 退距控制"
    assert second["content"] == "补充退距要求见第三节。"
