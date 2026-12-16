"""Live full-stack Agent E2E verification for MVP 1.0 (Real DeepSeek LLM + Real pgvector/Ollama + Real PostGIS).

Simulates only the browser side of the Browser Continuation protocol (executing
import_vector_dataset / inspect_layer_features / get_feature_geometry / render_geojson_layer /
select_region / set_vector_style / fit_vector_layer / locate_map exactly as OpenLayers does),
while running the REAL:
  - SearchApplicationService + AgentRuntime + MainController (DeepSeek)
  - HybridRetrievalPort (pgvector + Ollama qwen3-embedding)
  - GeoSQL (`spatial_control_features` + `spatial_regions` in local PostGIS)
  - SpatialService (`create_buffer` with `source_evidence_id` + `overlay`)
  - AnswerGenerator + PublicationBoundary (Frozen Evidence)

Runs 3 complete business scenarios sequentially:
  1. Scenario A (`site_conflict.geojson`): Shuangliu (`510116`) expressway setback conflict check.
  2. Scenario B (`site_compliant.geojson`): Shuangliu (`510116`) compliant site check (0 encroachment).
  3. Scenario C (`site_multi_constraint.geojson`): Shuangliu (`510116`) dual-constraint check
     (expressway 30m setback + ecological protection redline HARD_VETO) & batch layer rendering.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = REPO_ROOT / "evals" / "fixtures" / "site_selection_demo"
RESULT_PATH = REPO_ROOT / "evals" / "results" / "mvp1_live_agent_e2e.json"

sys.path.insert(0, str((REPO_ROOT / "Backend").resolve()))

from app.api.search_routes import _build_search_application_service  # noqa: E402
from app.core.database import db_manager  # noqa: E402
from app.models.search_models import BrowserToolReceipt, SearchRequest  # noqa: E402
from app.services.document_asset_service import DocumentAssetService  # noqa: E402
from app.services.document_contract_service import DocumentContractService  # noqa: E402
from app.services.search_service import SearchService  # noqa: E402


class SimulatedOpenLayersBrowser:
    """Deterministic browser-side executor mirroring frontendExecutor.ts and admission.py."""

    def __init__(self, *, file_ref: str, file_name: str, site_fc: dict[str, Any]) -> None:
        self.file_ref = file_ref
        self.file_name = file_name
        self.site_fc = site_fc
        self.site_feature = site_fc["features"][0]
        self.revision = 1
        self.user_layers: list[dict[str, Any]] = []
        self.rendered_layers: list[dict[str, Any]] = []
        self.active_region: dict[str, str] = {"adcode": "510116", "name": "双流区"}
        self.viewport: dict[str, Any] = {
            "center": [103.95, 30.56],
            "zoom": 14,
            "crs": "EPSG:4326",
        }

    def map_context(self) -> dict[str, Any]:
        return {
            "schema_version": 2,
            "dimension": "2d",
            "revision": self.revision,
            "ready": True,
            "viewport": dict(self.viewport),
            "supported_tools": [
                "import_vector_dataset",
                "set_layer_visibility",
                "set_vector_style",
                "fit_vector_layer",
                "locate_map",
                "select_region",
                "inspect_layer_features",
                "get_feature_geometry",
                "render_geojson_layer",
            ],
            "available_files": [
                {
                    "file_ref": self.file_ref,
                    "name": self.file_name,
                    "format": "geojson",
                    "parts": [],
                }
            ],
            "active_region": dict(self.active_region),
            "layer_tree": [],
            "user_layers": list(self.user_layers),
        }

    def execute(self, action: dict[str, Any]) -> dict[str, Any]:
        action_type = str(action.get("type") or "")
        payload = dict(action.get("payload") or {})
        self.revision += 1

        if action_type == "import_vector_dataset":
            layer_ref = f"ul_{self.file_ref}"
            layer_name = str(payload.get("name") or self.file_name)
            geom_type = str((self.site_feature.get("geometry") or {}).get("type") or "Polygon")
            feature_ref = f"uf_{self.file_ref}_0"
            layer_summary = {
                "layer_ref": layer_ref,
                "name": layer_name,
                "geometry_types": [geom_type],
                "feature_count": len(self.site_fc.get("features") or [self.site_feature]),
                "feature_refs": [feature_ref],
                "visible": True,
                "style": {},
            }
            if not any(item["layer_ref"] == layer_ref for item in self.user_layers):
                self.user_layers.append(layer_summary)
            return {"status": "succeeded", "output": layer_summary}

        if action_type == "inspect_layer_features":
            return {
                "status": "succeeded",
                "output": {
                    "layer_ref": payload.get("layer_ref"),
                    "offset": int(payload.get("offset", 0)),
                    "limit": int(payload.get("limit", 20)),
                    "total": 1,
                    "features": [
                        {
                            "feature_ref": f"uf_{self.file_ref}_0",
                            "layer_ref": payload.get("layer_ref"),
                            "geometry_type": (self.site_feature.get("geometry") or {}).get("type"),
                            "properties": dict(self.site_feature.get("properties") or {}),
                        }
                    ],
                },
            }

        if action_type == "get_feature_geometry":
            return {
                "status": "succeeded",
                "output": {
                    "feature_ref": payload.get("feature_ref"),
                    "layer_ref": f"ul_{self.file_ref}",
                    "geometry": self.site_feature["geometry"],
                    "properties": dict(self.site_feature.get("properties") or {}),
                },
            }

        if action_type == "render_geojson_layer":
            layers_arg = payload.get("layers")
            if isinstance(layers_arg, list) and layers_arg:
                rendered: list[dict[str, Any]] = []
                for spec in layers_arg:
                    idx = len(self.rendered_layers) + 1
                    layer_ref = f"ul_rendered_{idx}"
                    name = str(spec.get("name") or f"Spatial result {idx}")
                    geom_type = str((spec.get("geojson") or {}).get("type") or "Polygon")
                    entry = {
                        "layer_ref": layer_ref,
                        "name": name,
                        "geometry_types": [geom_type],
                        "feature_count": 1,
                        "feature_refs": [f"uf_rendered_{idx}"],
                        "visible": True,
                        "style": dict(spec.get("style") or {}),
                    }
                    self.user_layers.append(entry)
                    self.rendered_layers.append(entry)
                    rendered.append(entry)
                return {
                    "status": "succeeded",
                    "output": {
                        "layers": rendered,
                        "layer_refs": [item["layer_ref"] for item in rendered],
                        "layer_count": len(rendered),
                        "layer_ref": rendered[-1]["layer_ref"],
                        "name": "、".join(item["name"] for item in rendered),
                    },
                }

            idx = len(self.rendered_layers) + 1
            layer_ref = f"ul_rendered_{idx}"
            name = str(payload.get("name") or f"Spatial result {idx}")
            geom_type = str((payload.get("geojson") or {}).get("type") or "Polygon")
            entry = {
                "layer_ref": layer_ref,
                "name": name,
                "geometry_types": [geom_type],
                "feature_count": 1,
                "feature_refs": [f"uf_rendered_{idx}"],
                "visible": True,
                "style": dict(payload.get("style") or {}),
            }
            self.user_layers.append(entry)
            self.rendered_layers.append(entry)
            return {"status": "succeeded", "output": entry}

        if action_type == "select_region":
            adcode = str(payload.get("adcode") or "510116")
            name = str(payload.get("name") or "双流区")
            self.active_region = {"adcode": adcode, "name": name}
            return {"status": "succeeded", "output": dict(self.active_region)}

        if action_type == "locate_map":
            lon = float(payload.get("longitude", 103.95))
            lat = float(payload.get("latitude", 30.56))
            zoom = float(payload.get("zoom", 14))
            self.viewport = {"center": [lon, lat], "zoom": zoom, "crs": "EPSG:4326"}
            return {"status": "succeeded", "output": {"center": [lon, lat], "zoom": zoom}}

        return {"status": "succeeded", "output": {"ok": True}}


async def run_scenario(
    *,
    app_svc: Any,
    scenario_id: str,
    fixture_name: str,
    file_ref: str,
    query: str,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    site_fc = json.loads((FIXTURE_DIR / fixture_name).read_text(encoding="utf-8"))
    browser = SimulatedOpenLayersBrowser(
        file_ref=file_ref,
        file_name=fixture_name,
        site_fc=site_fc,
    )
    session_id = f"live-e2e-{scenario_id}-{uuid4().hex[:8]}"
    principal_id = "thesis-live-verifier"

    print(f"\n=== Running {scenario_id} ({fixture_name}, session={session_id}) ===", flush=True)
    resp = await app_svc.execute(
        SearchRequest(
            query=query,
            session_id=session_id,
            mode="agent",
            use_generation=True,
            compliance_mode=True,
            map_context=browser.map_context(),
        ),
        generation_allowed=True,
        principal_id=principal_id,
    )

    browser_steps: list[dict[str, Any]] = []
    max_continuations = 16
    step = 0
    while getattr(resp, "continuation_token", None) and getattr(resp, "map_action", None) and step < max_continuations:
        step += 1
        raw_action = resp.map_action
        action = (
            raw_action
            if isinstance(raw_action, dict)
            else resp.serialize_map_action(raw_action) or {}
        )
        action_type = str(action.get("type") or "")
        payload = dict(action.get("payload") or {})
        outcome = browser.execute(action)
        batch_count = len(payload.get("layers")) if isinstance(payload.get("layers"), list) else None
        step_info = {
            "step": step,
            "action_type": action_type,
            "name": payload.get("name"),
            "batch_count": batch_count,
            "status": outcome["status"],
        }
        browser_steps.append(step_info)
        print(
            f"[{scenario_id} BROWSER_STEP {step}] {action_type} "
            f"(name={step_info['name']}, batch_count={batch_count}) -> {outcome['status']}",
            flush=True,
        )
        receipt = BrowserToolReceipt(
            tool_call_id=str(resp.pending_tool_call_id),
            tool_name=action_type,
            status=outcome["status"],
            output=outcome.get("output"),
            effect={"effect_status": "applied", "state_revision": browser.revision},
            map_context=browser.map_context(),
        )
        resp = await app_svc.execute(
            SearchRequest(
                query=query,
                session_id=session_id,
                mode="agent",
                use_generation=True,
                compliance_mode=True,
                continuation_token=resp.continuation_token,
                browser_tool_receipt=receipt,
                map_context=browser.map_context(),
            ),
            generation_allowed=True,
            principal_id=principal_id,
        )

    elapsed_seconds = round(time.perf_counter() - t0, 2)
    answer_text = resp.generated_answer or ""

    # Pull server-side persisted events to inspect full tool call sequence & batching
    store = app_svc.agent_runtime.session_store
    events = await store.list_events(principal_id, session_id)
    tool_events = [
        {
            "event_type": ev.event_type,
            "turn_id": ev.turn_id,
            "tool_name": ev.payload.get("tool_name"),
            "status": ev.payload.get("status"),
            "result_summary": ev.payload.get("result_summary"),
            "error_code": (
                (ev.payload.get("result_summary") or {}).get("error_code")
                if isinstance(ev.payload.get("result_summary"), dict)
                else None
            )
            or (
                ((ev.payload.get("result_summary") or {}).get("error") or {}).get("code")
                if isinstance(ev.payload.get("result_summary"), dict)
                and isinstance((ev.payload.get("result_summary") or {}).get("error"), dict)
                else None
            )
            or (
                (ev.payload.get("error") or {}).get("code")
                if isinstance(ev.payload.get("error"), dict)
                else None
            ),
        }
        for ev in events
        if ev.event_type in {"tool_started", "tool_completed", "browser_tool_requested", "browser_tool_completed"}
    ]

    summary = {
        "scenario_id": scenario_id,
        "fixture": fixture_name,
        "session_id": session_id,
        "elapsed_seconds": elapsed_seconds,
        "publication_state": resp.publication_state,
        "final_mode": resp.final_mode,
        "pending_leftover": bool(resp.continuation_token),
        "browser_steps": browser_steps,
        "batch_render_used": any(
            s.get("action_type") == "render_geojson_layer" and (s.get("batch_count") or 0) > 1
            for s in browser_steps
        ),
        "rendered_layers": [
            {"name": l["name"], "layer_ref": l["layer_ref"], "style": l.get("style")}
            for l in browser.rendered_layers
        ],
        "citation_count": len(resp.results or []),
        "citations": [{"id": r.id, "title": r.title, "similarity": r.similarity} for r in (resp.results or [])],
        "tool_events": tool_events,
        "answer_length": len(answer_text),
        "answer_text": answer_text,
    }
    print(
        f"=== Finished {scenario_id}: state={summary['publication_state']}, "
        f"elapsed={elapsed_seconds}s, citations={summary['citation_count']}, "
        f"rendered_layers={len(browser.rendered_layers)}, batch_render={summary['batch_render_used']} ===",
        flush=True,
    )
    return summary


async def main() -> None:
    await db_manager.initialize()
    try:
        app_svc = _build_search_application_service(
            search_service=SearchService(),
            asset_service=DocumentAssetService(),
            contract_service=DocumentContractService(),
        )

        scenario_1 = await run_scenario(
            app_svc=app_svc,
            scenario_id="scenario_conflict",
            fixture_name="site_conflict.geojson",
            file_ref="file-site-conflict-01",
            query=(
                "请按四川省成都市双流区现行规范，核查我已上传的拟建地块 site_conflict.geojson "
                "是否侵入周边高速公路建筑控制区；如存在压占，请在地图上标注管控缓冲带、压占冲突区与扣减后的合规净用地，"
                "并给出规范依据和精确面积占比。"
            ),
        )

        scenario_2 = await run_scenario(
            app_svc=app_svc,
            scenario_id="scenario_compliant",
            fixture_name="site_compliant.geojson",
            file_ref="file-site-compliant-01",
            query=(
                "请按四川省成都市双流区现行规范，核查我已上传的拟建地块 site_compliant.geojson "
                "是否侵入周边高速公路建筑控制区，并给出规范依据与面积核算结论。"
            ),
        )

        scenario_3 = await run_scenario(
            app_svc=app_svc,
            scenario_id="scenario_multi_constraint_veto",
            fixture_name="site_multi_constraint.geojson",
            file_ref="file-site-multi-constraint-01",
            query=(
                "请按四川省成都市双流区现行规范与全国生态保护红线管理规定，综合核查我已上传的拟建地块 "
                "site_multi_constraint.geojson 是否同时侵入周边高速公路 30米 建筑控制区与双流区生态保护红线 "
                "DEMO-ECO-SL-01；说明高速退距压占与生态保护红线刚性禁建一票否决结论及规范依据（含《公路安全保护条例》"
                "与自然资发〔2022〕142号），请批量在地图上渲染高速管控带、生态红线压占区、高速压占冲突区与扣减后的合规净用地，"
                "并给出精确面积与占比核算。"
            ),
        )

        combined = {
            "scenarios": [scenario_1, scenario_2, scenario_3],
        }
        RESULT_PATH.parent.mkdir(parents=True, exist_ok=True)
        RESULT_PATH.write_text(json.dumps(combined, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nSaved full trace to {RESULT_PATH}", flush=True)
    finally:
        await db_manager.close()


if __name__ == "__main__":
    asyncio.run(main())
