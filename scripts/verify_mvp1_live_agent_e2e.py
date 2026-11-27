"""Live full-stack Agent E2E verification for MVP 1.0 (Real DeepSeek LLM + Real pgvector/Ollama + Real PostGIS).

Simulates only the browser side of the Browser Continuation protocol (executing
import_vector_dataset / inspect_layer_features / get_feature_geometry / render_geojson_layer
on `site_conflict.geojson` exactly as OpenLayers does), while running the REAL:
  - AgentRuntime + MainController (DeepSeek)
  - HybridRetrievalPort (pgvector + Ollama qwen3-embedding)
  - GeoSQL (`spatial_control_features` in local PostGIS)
  - SpatialService (`create_buffer` with `source_evidence_id` + `overlay`)
  - AnswerGenerator + PublicationBoundary (Frozen Evidence)
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_PATH = REPO_ROOT / "evals" / "fixtures" / "site_selection_demo" / "site_conflict.geojson"
RESULT_PATH = REPO_ROOT / "evals" / "results" / "mvp1_live_agent_e2e.json"

sys.path.insert(0, str((REPO_ROOT / "Backend").resolve()))

from app.api.search_routes import _build_search_application_service  # noqa: E402
from app.core.database import db_manager  # noqa: E402
from app.models.search_models import SearchRequest  # noqa: E402
from app.services.document_asset_service import DocumentAssetService  # noqa: E402
from app.services.document_contract_service import DocumentContractService  # noqa: E402
from app.services.search_service import SearchService  # noqa: E402


class SimulatedOpenLayersBrowser:
    """Deterministic browser-side executor mirroring frontendExecutor.ts for site_conflict.geojson."""

    def __init__(self, site_fc: dict[str, Any]) -> None:
        self.site_fc = site_fc
        self.site_feature = site_fc["features"][0]
        self.user_layers: list[dict[str, Any]] = []
        self.rendered_layers: list[dict[str, Any]] = []
        self.active_region: dict[str, Any] = {"adcode": "510000", "region_name": "四川省"}

    def map_context(self) -> dict[str, Any]:
        return {
            "schema_version": 2,
            "viewport": {"center": [103.95, 30.56], "zoom": 14, "projection": "EPSG:3857"},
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
                    "file_ref": "file-site-conflict-01",
                    "name": "site_conflict.geojson",
                    "kind": "geojson",
                    "size_bytes": 1024,
                }
            ],
            "active_region": self.active_region,
            "layer_tree": [],
            "user_layers": self.user_layers,
        }

    def execute(self, action: dict[str, Any]) -> dict[str, Any]:
        action_type = action.get("type")
        if action_type == "import_vector_dataset":
            layer_ref = "layer-site-conflict-01"
            if not any(l["layer_ref"] == layer_ref for l in self.user_layers):
                self.user_layers.append(
                    {
                        "layer_ref": layer_ref,
                        "name": action.get("name") or "[待审地块] site_conflict",
                        "visible": True,
                        "feature_count": 1,
                        "feature_refs": ["feat-site-conflict-01"],
                    }
                )
            return {"status": "succeeded", "result": {"layer_ref": layer_ref, "feature_count": 1}}

        if action_type == "inspect_layer_features":
            return {
                "status": "succeeded",
                "result": {
                    "layer_ref": action.get("layer_ref"),
                    "total": 1,
                    "features": [
                        {
                            "feature_ref": "feat-site-conflict-01",
                            "properties": self.site_feature["properties"],
                        }
                    ],
                },
            }

        if action_type == "get_feature_geometry":
            return {
                "status": "succeeded",
                "result": {
                    "feature_ref": action.get("feature_ref"),
                    "geometry": self.site_feature["geometry"],
                },
            }

        if action_type == "render_geojson_layer":
            idx = len(self.rendered_layers) + 1
            layer_ref = f"layer-rendered-{idx}"
            name = action.get("name") or f"result-{idx}"
            entry = {
                "layer_ref": layer_ref,
                "name": name,
                "visible": True,
                "feature_count": 1,
                "style": action.get("style"),
            }
            self.user_layers.append(entry)
            self.rendered_layers.append(entry)
            return {"status": "succeeded", "result": {"layer_ref": layer_ref, "name": name}}

        if action_type == "select_region":
            self.active_region = {
                "adcode": action.get("adcode") or "510000",
                "region_name": action.get("region_name") or "四川省",
            }
            return {"status": "succeeded", "result": {"active_region": self.active_region}}

        return {"status": "succeeded", "result": {"ok": True}}


async def main() -> None:
    await db_manager.initialize()
    try:
        site_fc = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        browser = SimulatedOpenLayersBrowser(site_fc)
        app_svc = _build_search_application_service(
            search_service=SearchService(),
            asset_service=DocumentAssetService(),
            contract_service=DocumentContractService(),
        )

        query = (
            "请按四川省成都市双流区现行规范，核查我已上传的拟建地块 site_conflict.geojson "
            "是否侵入周边高速公路建筑控制区；如存在压占，请标注管控缓冲带、压占冲突区与扣减后的合规净用地，"
            "并给出规范依据和精确面积占比。"
        )
        session_id = "mvp1-live-e2e-session-01"
        resp = await app_svc.execute(
            SearchRequest(
                query=query,
                session_id=session_id,
                mode="agent",
                use_generation=True,
                map_context=browser.map_context(),
            ),
            generation_allowed=True,
            principal_id="thesis-verifier",
        )

        browser_steps = []
        max_continuations = 14
        step = 0
        while getattr(resp, "continuation_token", None) and getattr(resp, "map_action", None) and step < max_continuations:
            step += 1
            action = resp.map_action if isinstance(resp.map_action, dict) else resp.map_action.model_dump()
            receipt = browser.execute(action)
            browser_steps.append({"step": step, "action_type": action.get("type"), "name": action.get("name")})
            print(f"[BROWSER_STEP {step}] {action.get('type')} ({action.get('name')}) -> {receipt['status']}")
            resp = await app_svc.execute(
                SearchRequest(
                    query=query,
                    session_id=session_id,
                    mode="agent",
                    use_generation=True,
                    continuation_token=resp.continuation_token,
                    tool_receipt=receipt,
                    map_context=browser.map_context(),
                ),
                generation_allowed=True,
                principal_id="thesis-verifier",
            )

        answer_text = resp.generated_answer or ""
        summary = {
            "final_status": getattr(resp, "agent_status", None) or ("published" if answer_text else "unknown"),
            "browser_steps": browser_steps,
            "rendered_layers": [l["name"] for l in browser.rendered_layers],
            "citation_count": len(resp.results or []),
            "answer_length": len(answer_text),
            "answer_preview": answer_text[:1000],
            "has_30m": "30" in answer_text,
            "has_area_metrics": any(tok in answer_text for tok in ("11,972", "11972", "3,002", "3002", "25.08", "8,969", "8969")),
        }
        RESULT_PATH.parent.mkdir(parents=True, exist_ok=True)
        RESULT_PATH.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print("[LIVE_AGENT_E2E_SUMMARY]:", json.dumps(summary, ensure_ascii=False, indent=2))
    finally:
        await db_manager.close()


if __name__ == "__main__":
    asyncio.run(main())
