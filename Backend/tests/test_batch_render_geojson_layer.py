from __future__ import annotations

from typing import Any

import pytest

from app.services.agent.event_projection import public_event_payload
from app.services.agent.evidence import EvidenceLedger
from app.services.agent.geometry_store import GeometryRefStore
from app.services.agent.tool_runtime import ToolCall, ToolExecutionError, ToolRuntime
from app.services.agent.tools import RenderGeoJsonLayerInput, build_default_tool_registry
from app.services.rag.contracts import RetrievalDiagnostics, RetrievalResult

POLYGON_BUFFER = {
    "type": "Polygon",
    "coordinates": [
        [
            [104.059, 30.6594],
            [104.071, 30.6594],
            [104.071, 30.6604],
            [104.059, 30.6604],
            [104.059, 30.6594],
        ]
    ],
}
POLYGON_CONFLICT = {
    "type": "Polygon",
    "coordinates": [
        [
            [104.062, 30.6595],
            [104.066, 30.6595],
            [104.066, 30.6604],
            [104.062, 30.6604],
            [104.062, 30.6595],
        ]
    ],
}
POLYGON_NET = {
    "type": "Polygon",
    "coordinates": [
        [
            [104.062, 30.6604],
            [104.066, 30.6604],
            [104.066, 30.6608],
            [104.062, 30.6608],
            [104.062, 30.6604],
        ]
    ],
}


class _DummyRetrievalPort:
    async def retrieve(self, query: Any) -> RetrievalResult:
        return RetrievalResult(
            candidates=(),
            embedding_available=True,
            diagnostics=RetrievalDiagnostics(
                attempted_channels=("vector",),
                succeeded_channels=("vector",),
                unavailable_channels=(),
            ),
        )


def _make_runtime(store: GeometryRefStore | None = None) -> ToolRuntime:
    return ToolRuntime(
        retrieval_port=_DummyRetrievalPort(),
        evidence_ledger=EvidenceLedger(session_id="sess-batch-render"),
        geometry_store=store,
    )


@pytest.mark.asyncio
async def test_render_geojson_layer_single_layer_backward_compatibility() -> None:
    store = GeometryRefStore()
    ref_buf = store.put(POLYGON_BUFFER, label="buffer")
    runtime = _make_runtime(store)

    obs_inline = await runtime.execute(
        turn_id="t1",
        call=ToolCall(
            tool_call_id="single-inline",
            name="render_geojson_layer",
            arguments={
                "geojson": POLYGON_BUFFER,
                "name": "[管控带] 30m缓冲区",
                "style": {"stroke": {"color": "#f59e0b", "width": 2}},
            },
        ),
    )
    assert obs_inline.status == "browser_execution_required"
    payload_inline = obs_inline.payload["map_action"]["payload"]
    assert payload_inline["geojson"] == POLYGON_BUFFER
    assert payload_inline["name"] == "[管控带] 30m缓冲区"
    assert payload_inline["layers"] is None

    obs_ref = await runtime.execute(
        turn_id="t1",
        call=ToolCall(
            tool_call_id="single-ref",
            name="render_geojson_layer",
            arguments={
                "geometry_ref": ref_buf,
                "name": "[管控带] 引用缓冲区",
            },
        ),
    )
    assert obs_ref.status == "browser_execution_required"
    payload_ref = obs_ref.payload["map_action"]["payload"]
    assert payload_ref["geojson"] == POLYGON_BUFFER
    assert payload_ref["geometry_ref"] == ref_buf
    assert payload_ref["layers"] is None


@pytest.mark.asyncio
async def test_render_geojson_layer_batch_layers_resolves_geometry_refs_and_preserves_inline() -> None:
    store = GeometryRefStore()
    ref_buf = store.put(POLYGON_BUFFER, label="buffer")
    ref_conflict = store.put(POLYGON_CONFLICT, label="conflict")
    runtime = _make_runtime(store)

    obs = await runtime.execute(
        turn_id="t1",
        call=ToolCall(
            tool_call_id="batch-1",
            name="render_geojson_layer",
            arguments={
                "layers": [
                    {
                        "geometry_ref": ref_buf,
                        "name": "[管控带] 30m管控带",
                        "style": {
                            "stroke": {"color": "#f59e0b", "width": 2},
                            "fill": {"color": "#fbbf24", "opacity": 0.25},
                        },
                    },
                    {
                        "geometry_ref": ref_conflict,
                        "name": "[压占冲突] 压占冲突区",
                        "style": {
                            "stroke": {"color": "#dc2626", "width": 2.5},
                            "fill": {"color": "#ef4444", "opacity": 0.45},
                        },
                    },
                    {
                        "geojson": POLYGON_NET,
                        "name": "[合规净用地] 净用地范围",
                    },
                ]
            },
        ),
    )

    assert obs.status == "browser_execution_required"
    map_action = obs.payload["map_action"]
    assert map_action["type"] == "render_geojson_layer"
    layers = map_action["payload"]["layers"]
    assert isinstance(layers, list)
    assert len(layers) == 3

    assert layers[0]["geometry_ref"] == ref_buf
    assert layers[0]["geojson"] == POLYGON_BUFFER
    assert layers[0]["name"] == "[管控带] 30m管控带"
    assert layers[0]["style"]["stroke"]["color"] == "#f59e0b"

    assert layers[1]["geometry_ref"] == ref_conflict
    assert layers[1]["geojson"] == POLYGON_CONFLICT
    assert layers[1]["name"] == "[压占冲突] 压占冲突区"

    assert layers[2]["geometry_ref"] is None
    assert layers[2]["geojson"] == POLYGON_NET
    assert layers[2]["name"] == "[合规净用地] 净用地范围"


@pytest.mark.asyncio
async def test_render_geojson_layer_rejects_mixed_single_and_batch_arguments() -> None:
    store = GeometryRefStore()
    ref_buf = store.put(POLYGON_BUFFER, label="buffer")
    runtime = _make_runtime(store)

    with pytest.raises(ToolExecutionError):
        await runtime.execute(
            turn_id="t1",
            call=ToolCall(
                tool_call_id="mixed-geojson",
                name="render_geojson_layer",
                arguments={
                    "geojson": POLYGON_BUFFER,
                    "layers": [{"geometry_ref": ref_buf, "name": "layer-1"}],
                },
            ),
        )

    with pytest.raises(ToolExecutionError):
        await runtime.execute(
            turn_id="t1",
            call=ToolCall(
                tool_call_id="mixed-ref",
                name="render_geojson_layer",
                arguments={
                    "geometry_ref": ref_buf,
                    "layers": [{"geojson": POLYGON_CONFLICT, "name": "layer-2"}],
                },
            ),
        )

    with pytest.raises(ValueError):
        RenderGeoJsonLayerInput.model_validate(
            {
                "layers": [
                    {"geojson": POLYGON_BUFFER, "geometry_ref": ref_buf, "name": "both"},
                ]
            }
        )

    with pytest.raises(ValueError):
        RenderGeoJsonLayerInput.model_validate({"layers": []})


@pytest.mark.asyncio
async def test_render_geojson_layer_batch_missing_geometry_ref_returns_invalid_geometry_ref() -> None:
    store = GeometryRefStore()
    ref_buf = store.put(POLYGON_BUFFER, label="buffer")
    runtime = _make_runtime(store)

    obs = await runtime.execute(
        turn_id="t1",
        call=ToolCall(
            tool_call_id="batch-missing-ref",
            name="render_geojson_layer",
            arguments={
                "layers": [
                    {"geometry_ref": ref_buf, "name": "[管控带] 正常"},
                    {"geometry_ref": "geom_404", "name": "[压占冲突] 缺失"},
                ]
            },
        ),
    )

    assert obs.status == "failed"
    assert obs.payload["error_code"] == "INVALID_GEOMETRY_REF"
    assert "geom_404" in obs.payload["error"]


def test_render_geojson_layer_tool_spec_and_event_projection() -> None:
    registry = build_default_tool_registry()
    spec = registry.get("render_geojson_layer")
    assert "layers" in spec.description
    assert "layers" in spec.use_when

    projected = public_event_payload(
        "browser_tool_requested",
        {
            "tool_name": "render_geojson_layer",
            "tool_call_id": "batch-evt-1",
            "arguments": {
                "layers": [
                    {
                        "geometry_ref": "geom_01",
                        "name": "[管控带] 30m",
                        "style": {"stroke": {"color": "#f59e0b", "secret": "drop"}},
                    },
                    {
                        "geojson": POLYGON_NET,
                        "name": "[合规净用地] 净用地",
                    },
                ]
            },
        },
    )
    projected_layers = projected["arguments"]["layers"]
    assert len(projected_layers) == 2
    assert projected_layers[0] == {
        "name": "[管控带] 30m",
        "geometry_ref": "geom_01",
        "style": {"stroke": {"color": "#f59e0b"}},
    }
    assert projected_layers[1] == {
        "name": "[合规净用地] 净用地",
        "geojson": {"type": "Polygon"},
    }
    assert "coordinates" not in str(projected)
    assert "drop" not in str(projected)
