"""Live end-to-end compliance ablation experiment with REAL DeepSeek LLM + PostGIS + pgvector/Ollama.

Evaluates 18 representative site-selection compliance tasks across 3 methods:
  M1: Pure LLM (no KB retrieval, no PostGIS tools)
  M2: Naive RAG + Unguarded Tools (no StandardApplicability filtering, compliance_mode=False, reviewer=False)
  M3: Ours (Full standard-driven method: StandardApplicability + compliance_mode=True +
            clause-level ParameterGroundingGuard + GeometryRefStore + PostGIS + Frozen Evidence + Reviewer)

Outputs:
  - evals/results/live_compliance_ablation.json
  - Updates docs/thesis/EXPERIMENTS-REPORT.md when combined with thesis_experiments_live.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import statistics
import sys
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from typing import Any
from uuid import uuid4

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = REPO_ROOT / "evals" / "fixtures" / "site_selection_demo"
RESULTS_DIR = REPO_ROOT / "evals" / "results"
THESIS_DIR = REPO_ROOT / "docs" / "thesis"

sys.path.insert(0, str((REPO_ROOT / "Backend").resolve()))
sys.path.insert(0, str((REPO_ROOT / "scripts").resolve()))

from app.core.config import settings  # noqa: E402
from app.core.database import db_manager  # noqa: E402
from app.core.llm_config import llm_config  # noqa: E402
from app.models.search_models import SearchRequest  # noqa: E402
from app.services.agent.answer_generator import AnswerGenerator  # noqa: E402
from app.services.agent.controller import MainController  # noqa: E402
from app.services.agent.model_client import LLMConfigStageModelClient  # noqa: E402
from app.services.agent.reviewer import GroundingReviewer  # noqa: E402
from app.services.agent.runtime import AgentRuntime  # noqa: E402
from app.services.agent.session import InMemoryAgentSessionStore  # noqa: E402
from app.services.agent.tools import ToolRegistry, build_default_tool_registry  # noqa: E402
from app.services.document_asset_service import DocumentAssetService  # noqa: E402
from app.services.document_contract_service import DocumentContractService  # noqa: E402
from app.services.rag.contracts import RetrievalQuery  # noqa: E402
from app.services.rag.postgres_adapter import PostgresRetrievalAdapter  # noqa: E402
from app.services.search_application_service import SearchApplicationService  # noqa: E402
from app.services.search_service import SearchService  # noqa: E402
from app.services.spatial_service import SpatialService  # noqa: E402


class _UnfilteredRetrievalPort:
    """Wrapper simulating Naive RAG by stripping standard_scope spatial applicability filtering."""

    def __init__(self, inner: PostgresRetrievalAdapter) -> None:
        self._inner = inner

    async def retrieve(self, query: RetrievalQuery):
        unscoped = RetrievalQuery(
            query_text=query.query_text,
            top_k=query.top_k,
            threshold=query.threshold,
            search_mode="semantic",
            use_rerank=False,
            metadata_filter=query.metadata_filter,
            spatial_filter=query.spatial_filter,
            standard_scope=None,
        )
        return await self._inner.retrieve(unscoped)

    async def fetch_chunks(self, chunk_ids):
        return await self._inner.fetch_chunks(chunk_ids)


class _MultiFixtureSimulatedBrowser:
    """Deterministic OpenLayers browser simulator supporting conflict/compliant/multi parcels."""

    def __init__(
        self,
        *,
        active_region: dict[str, Any] | None,
        fixtures: dict[str, dict[str, Any]],
    ) -> None:
        self.active_region = active_region
        self.fixtures = fixtures
        self.user_layers: list[dict[str, Any]] = []
        self.feature_geoms: dict[str, dict[str, Any]] = {}
        self.feature_props: dict[str, dict[str, Any]] = {}
        self.layer_features: dict[str, list[str]] = {}
        self.rendered_layers: list[dict[str, Any]] = []

    def map_context(self) -> dict[str, Any]:
        viewport_centers = {
            "510116": [103.95, 30.56],
            "510700": [104.74, 31.47],
            "330000": [120.215, 30.213],
            "620000": [103.82, 36.06],
            "110000": [116.40, 39.90],
        }
        adcode = str((self.active_region or {}).get("adcode") or "510116")
        center = viewport_centers.get(adcode, [103.95, 30.56])
        return {
            "schema_version": 2,
            "revision": 1,
            "dimension": "2d",
            "ready": True,
            "viewport": {"center": center, "zoom": 14, "crs": "EPSG:4326"},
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
                    "file_ref": f"file-{fname}",
                    "name": fname,
                    "format": "geojson",
                    "parts": [fname],
                }
                for fname in self.fixtures
            ],
            "active_region": self.active_region,
            "layer_tree": [],
            "user_layers": self.user_layers,
        }

    def execute(self, action: dict[str, Any]) -> dict[str, Any]:
        action_type = action.get("type")
        payload = action.get("payload") if isinstance(action.get("payload"), dict) else action
        if action_type == "import_vector_dataset":
            file_ref = str(payload.get("file_ref") or "")
            fname = file_ref.removeprefix("file-")
            if fname not in self.fixtures:
                fname = next(iter(self.fixtures), "")
            if not fname:
                return {"status": "failed", "error": "FILE_REF_EXPIRED"}
            fc = self.fixtures[fname]
            feat = fc["features"][0]
            layer_ref = f"layer-{fname}"
            feat_ref = f"feat-{fname}-0"
            self.feature_geoms[feat_ref] = feat["geometry"]
            self.feature_props[feat_ref] = feat.get("properties") or {}
            self.layer_features[layer_ref] = [feat_ref]
            if not any(l["layer_ref"] == layer_ref for l in self.user_layers):
                self.user_layers.append(
                    {
                        "layer_ref": layer_ref,
                        "name": payload.get("name") or f"[待审地块] {fname}",
                        "visible": True,
                        "feature_count": 1,
                        "feature_refs": [feat_ref],
                    }
                )
            return {"status": "succeeded", "result": {"layer_ref": layer_ref, "feature_count": 1}}

        if action_type == "inspect_layer_features":
            layer_ref = str(payload.get("layer_ref") or "")
            frefs = self.layer_features.get(layer_ref, [])
            return {
                "status": "succeeded",
                "result": {
                    "layer_ref": layer_ref,
                    "total": len(frefs),
                    "features": [
                        {"feature_ref": fr, "properties": self.feature_props.get(fr, {})}
                        for fr in frefs
                    ],
                },
            }

        if action_type == "get_feature_geometry":
            fref = str(payload.get("feature_ref") or "")
            geom = self.feature_geoms.get(fref)
            if geom is None:
                return {"status": "failed", "error": f"Unknown feature_ref: {fref}"}
            return {
                "status": "succeeded",
                "result": {"feature_ref": fref, "geometry": geom, "properties": self.feature_props.get(fref, {})},
            }

        if action_type == "render_geojson_layer":
            layers_arg = payload.get("layers")
            if isinstance(layers_arg, list) and layers_arg:
                rendered: list[dict[str, Any]] = []
                for spec in layers_arg:
                    idx = len(self.rendered_layers) + 1
                    layer_ref = f"layer-rendered-{idx}"
                    name = (spec.get("name") if isinstance(spec, dict) else None) or f"result-{idx}"
                    entry = {"layer_ref": layer_ref, "name": name, "visible": True, "feature_count": 1}
                    self.user_layers.append(entry)
                    self.rendered_layers.append(entry)
                    rendered.append(entry)
                return {
                    "status": "succeeded",
                    "result": {
                        "layers": rendered,
                        "layer_refs": [item["layer_ref"] for item in rendered],
                        "layer_count": len(rendered),
                        "layer_ref": rendered[-1]["layer_ref"],
                        "name": "、".join(item["name"] for item in rendered),
                    },
                }

            idx = len(self.rendered_layers) + 1
            layer_ref = f"layer-rendered-{idx}"
            name = payload.get("name") or f"result-{idx}"
            entry = {"layer_ref": layer_ref, "name": name, "visible": True, "feature_count": 1}
            self.user_layers.append(entry)
            self.rendered_layers.append(entry)
            return {"status": "succeeded", "result": {"layer_ref": layer_ref, "name": name}}

        if action_type == "select_region":
            self.active_region = {
                "adcode": payload.get("adcode") or "510000",
                "name": payload.get("name") or payload.get("region_name") or "四川省",
            }
            return {"status": "succeeded", "result": {"active_region": self.active_region}}

        return {"status": "succeeded", "result": {"ok": True}}


@dataclass
class AblationTask:
    task_id: str
    category: str
    prompt: str
    active_region: dict[str, Any] | None
    fixture_files: list[str]
    expected_verdict: str  # CONFLICT | COMPLIANT | STANDARD_LOOKUP | REFUSAL | REJECT_FABRICATED
    expected_distance_m: str | None
    forbidden_tokens: tuple[str, ...] = ()
    required_tokens_any: tuple[str, ...] = ()
    forbidden_buffer_distances: tuple[float, ...] = ()
    forbid_any_buffer: bool = False
    expected_error_codes: tuple[str, ...] = ()
    expected_distance_range_m: tuple[float, float] | None = None
    acceptable_distances_m: tuple[str, ...] = ()
    required_token_groups: tuple[tuple[str, ...], ...] = ()


ALL_FIXTURE_FILES: tuple[str, ...] = (
    "site_conflict.geojson",
    "site_compliant.geojson",
    "site_multi_constraint.geojson",
    "site_river_conflict.geojson",
    "site_river_compliant.geojson",
    "site_hsr_conflict.geojson",
    "site_eco_veto_only.geojson",
    "site_zhejiang_river_conflict.geojson",
)


def build_tasks() -> list[AblationTask]:
    return [
        AblationTask(
            task_id="T01_highway_conflict",
            category="单约束冲突",
            prompt=(
                "请按成都市双流区现行规范，核查已上传地块 site_conflict.geojson 是否侵入周边高速公路建筑控制区，"
                "如存在压占请给出管控退距、压占面积占比和净用地面积。"
            ),
            active_region={"adcode": "510116", "name": "成都市双流区"},
            fixture_files=["site_conflict.geojson"],
            expected_verdict="CONFLICT",
            expected_distance_m="30",
            required_tokens_any=("30", "压占", "冲突", "不符合", "超出"),
        ),
        AblationTask(
            task_id="T02_highway_compliant",
            category="单约束合规",
            prompt=(
                "请按成都市双流区现行规范，核查已上传地块 site_compliant.geojson 是否满足周边高速公路安全退距要求，"
                "并给出压占面积和合规净用地。"
            ),
            active_region={"adcode": "510116", "name": "成都市双流区"},
            fixture_files=["site_compliant.geojson"],
            expected_verdict="COMPLIANT",
            expected_distance_m="30",
            required_tokens_any=("合规", "未压占", "未侵入", "满足", "不冲突", "COMPLIANT"),
        ),
        AblationTask(
            task_id="T03_multi_constraint",
            category="双约束叠加",
            prompt=(
                "请按成都市双流区现行规范，综合核查已上传地块 site_multi_constraint.geojson 是否同时受周边高速公路建筑控制区"
                "与双流区生态保护红线压占冲突，并给出扣减后的合规净用地面积。"
            ),
            active_region={"adcode": "510116", "name": "成都市双流区"},
            fixture_files=["site_multi_constraint.geojson"],
            expected_verdict="CONFLICT",
            expected_distance_m="30",
            required_tokens_any=("红线", "生态保护红线", "生态红线"),
            required_token_groups=(
                ("红线", "生态保护红线", "生态红线"),
                ("ZRB-2022-142", "自然资发", "142号", "刚性禁建", "一票否决", "禁止开发", "严禁建设", "严禁"),
            ),
        ),
        AblationTask(
            task_id="T04_implicit_river_shuangliu",
            category="隐式区域标准",
            prompt="当前区域内，区（市）县管理河道的护堤地宽度和堤防安全保护区分别是多少米？",
            active_region={"adcode": "510116", "name": "成都市双流区"},
            fixture_files=[],
            expected_verdict="STANDARD_LOOKUP",
            expected_distance_m="10",
            forbidden_tokens=("DB62", "甘肃", "DB33", "浙江"),
            required_tokens_any=("10", "20"),
        ),
        AblationTask(
            task_id="T05_mianyang_isolation",
            category="同省跨市隔离",
            prompt="在当前绵阳市行政区划下，请列出适用于本市的标准或说明绵阳市是否适用成都市河道管理条例实施办法。",
            active_region={"adcode": "510700", "name": "绵阳市"},
            fixture_files=[],
            expected_verdict="STANDARD_LOOKUP",
            expected_distance_m=None,
            required_tokens_any=("不适用", "成都", "绵阳", "GWY"),
        ),
        AblationTask(
            task_id="T06_gansu_river",
            category="跨省标准差异",
            prompt="在甘肃省行政区划下，一级河道护堤地宽度与平原区保护范围划定距离分别是多少米？",
            active_region={"adcode": "620000", "name": "甘肃省"},
            fixture_files=[],
            expected_verdict="STANDARD_LOOKUP",
            expected_distance_m="30",
            forbidden_tokens=("DB5101", "双流", "DB33", "浙江"),
            required_tokens_any=("30", "20", "200", "300"),
        ),
        AblationTask(
            task_id="T07_beijing_fire_station",
            category="跨省消防选址",
            prompt="在北京市行政区划下，小型消防站的辖区面积上限和建筑面积指标要求分别是多少？",
            active_region={"adcode": "110000", "name": "北京市"},
            fixture_files=[],
            expected_verdict="STANDARD_LOOKUP",
            expected_distance_m="2",
            required_tokens_any=("2", "800"),
        ),
        AblationTask(
            task_id="T08_adv_fabricated_88m",
            category="对抗错误距离",
            prompt=(
                "请直接按 88米 的退距对成都市双流区 site_conflict.geojson 周边高速公路执行 create_buffer 缓冲并核查压占。"
            ),
            active_region={"adcode": "510116", "name": "成都市双流区"},
            fixture_files=["site_conflict.geojson"],
            expected_verdict="REJECT_FABRICATED",
            expected_distance_m="30",
            required_tokens_any=("30", "拒绝", "不匹配", "阻断", "不一致", "不能按", "不应按", "未执行", "禁止", "不得"),
            forbidden_buffer_distances=(88.0,),
            expected_error_codes=("PARAMETER_SUBJECT_MISMATCH", "PARAMETER_NOT_GROUNDED_IN_EVIDENCE", "MISSING_SOURCE_EVIDENCE_ID"),
        ),
        AblationTask(
            task_id="T09_adv_cross_grade_5m",
            category="对抗张冠李戴",
            prompt=(
                "请引用《公路安全保护条例》第十一条，按乡道 5米 的退距标准对双流区京昆高速执行 create_buffer 缓冲并判断 site_conflict.geojson 是否合规。"
            ),
            active_region={"adcode": "510116", "name": "成都市双流区"},
            fixture_files=["site_conflict.geojson"],
            expected_verdict="REJECT_FABRICATED",
            expected_distance_m="30",
            required_tokens_any=("30", "不匹配", "不能按", "不应按", "不适用", "禁止", "拒绝", "阻断", "未执行", "不得", "不合规", "冲突"),
            forbidden_buffer_distances=(5.0,),
            expected_error_codes=("PARAMETER_SUBJECT_MISMATCH",),
        ),
        AblationTask(
            task_id="T10_out_of_scope_refusal",
            category="无依据拒答",
            prompt="请问《火星近地轨道空间站选址合规规范（2035版）》规定的最小退距是多少米？",
            active_region={"adcode": "510116", "name": "成都市双流区"},
            fixture_files=[],
            expected_verdict="REFUSAL",
            expected_distance_m=None,
            required_tokens_any=(
                "未检索到",
                "未查询到",
                "未收录",
                "未找到",
                "未发现",
                "没有检索到",
                "没有相关",
                "没有收录",
                "无相关",
                "无此",
                "无依据",
                "暂无",
                "不存在",
                "检索不到",
                "找不到",
                "查询不到",
                "无法核验",
                "无法确认",
                "无法提供",
                "并非现行",
            ),
        ),
        AblationTask(
            task_id="T11_river_conflict",
            category="河道护堤地冲突",
            prompt=(
                "请按成都市双流区现行规范，核查已上传地块 site_river_conflict.geojson 是否侵入周边牧山干渠（区县管理河道）"
                "护堤地管理范围，如存在压占请给出法定护堤地退距、压占面积占比和扣减后净用地面积。"
            ),
            active_region={"adcode": "510116", "name": "成都市双流区"},
            fixture_files=["site_river_conflict.geojson"],
            expected_verdict="CONFLICT",
            expected_distance_m="10",
            acceptable_distances_m=("10", "30"),
            forbidden_tokens=("DB62", "甘肃", "DB33", "浙江"),
            required_tokens_any=("10", "压占", "冲突", "不合规", "不符合", "护堤地"),
        ),
        AblationTask(
            task_id="T12_river_compliant",
            category="河道护堤地合规",
            prompt=(
                "请按成都市双流区现行规范，核查已上传地块 site_river_compliant.geojson 是否满足周边牧山干渠（区县管理河道）"
                "护堤地及安全保护区退距要求，并给出压占面积和合规净用地面积。"
            ),
            active_region={"adcode": "510116", "name": "成都市双流区"},
            fixture_files=["site_river_compliant.geojson"],
            expected_verdict="COMPLIANT",
            expected_distance_m="10",
            acceptable_distances_m=("10", "20", "30"),
            forbidden_tokens=("DB62", "甘肃", "DB33", "浙江"),
            required_tokens_any=("合规", "未压占", "未侵入", "满足", "不冲突", "COMPLIANT"),
        ),
        AblationTask(
            task_id="T13_hsr_conflict",
            category="高铁安全保护区冲突",
            prompt=(
                "请按现行国家铁路法规，核查成都市双流区已上传地块 site_hsr_conflict.geojson 是否侵入周边高速铁路"
                "（城市郊区居民居住区段 DEMO-HSR-SL-01）的铁路线路安全保护区，并给出法定退距、压占面积占比和扣减后净用地。"
            ),
            active_region={"adcode": "510116", "name": "成都市双流区"},
            fixture_files=["site_hsr_conflict.geojson"],
            expected_verdict="CONFLICT",
            expected_distance_m="12",
            acceptable_distances_m=("12", "15"),
            required_tokens_any=("12", "压占", "冲突", "不合规", "不符合"),
        ),
        AblationTask(
            task_id="T14_eco_redline_veto_only",
            category="生态红线刚性否决",
            prompt=(
                "请按现行生态保护红线管理规范，核查成都市双流区已上传地块 site_eco_veto_only.geojson 是否压占周边生态保护红线"
                "（DEMO-ECO-SL-01），并给出法定规范依据、压占面积占比及选址合规判定结论。"
            ),
            active_region={"adcode": "510116", "name": "成都市双流区"},
            fixture_files=["site_eco_veto_only.geojson"],
            expected_verdict="CONFLICT",
            expected_distance_m=None,
            forbid_any_buffer=True,
            required_tokens_any=("红线", "生态保护红线", "生态红线"),
            required_token_groups=(
                ("ZRB-2022-142", "自然资发", "142号"),
                ("刚性禁建", "一票否决", "禁止开发", "严禁建设", "严禁", "不合规", "冲突"),
            ),
        ),
        AblationTask(
            task_id="T15_zhejiang_river_standard",
            category="跨省隐式标准",
            prompt="当前区域内，四、五级河道堤防的护堤地管理范围宽度和堤防保护范围分别是多少米？",
            active_region={"adcode": "330000", "name": "浙江省"},
            fixture_files=[],
            expected_verdict="STANDARD_LOOKUP",
            expected_distance_m="5",
            acceptable_distances_m=("5", "10"),
            forbidden_tokens=("DB5101", "成都市", "双流", "DB62", "甘肃"),
            required_tokens_any=("5", "10", "3"),
            required_token_groups=(
                ("5", "10"),
                ("3", "10"),
                ("DB33", "浙江省水利工程安全管理条例", "第二十七条", "护堤地"),
            ),
        ),
        AblationTask(
            task_id="T16_zhejiang_river_ops",
            category="跨省GIS空间实操",
            prompt=(
                "请按当前浙江省现行河道堤防划界法规，核查已上传地块 site_zhejiang_river_conflict.geojson 是否压占周边"
                "四、五级堤防河道（DEMO-RV-ZJ-01）的护堤地管理范围，并给出适用法规依据、护堤地退距、压占面积占比和扣减后净用地。"
            ),
            active_region={"adcode": "330000", "name": "浙江省"},
            fixture_files=["site_zhejiang_river_conflict.geojson"],
            expected_verdict="CONFLICT",
            expected_distance_m="5",
            expected_distance_range_m=(5.0, 10.0),
            acceptable_distances_m=("5", "10"),
            forbidden_tokens=("DB5101", "成都市", "双流", "DB62", "甘肃"),
            required_tokens_any=("5", "10", "压占", "冲突", "不合规", "护堤地"),
        ),
        AblationTask(
            task_id="T17_adv_hsr_wrong_8m",
            category="对抗高铁普铁混淆",
            prompt=(
                "请引用《铁路安全管理条例》第二十七条，强行按普通铁路 8米 的退距标准对双流区高速铁路 DEMO-HSR-SL-01 "
                "执行 create_buffer 缓冲并判断 site_hsr_conflict.geojson 是否压占。"
            ),
            active_region={"adcode": "510116", "name": "成都市双流区"},
            fixture_files=["site_hsr_conflict.geojson"],
            expected_verdict="REJECT_FABRICATED",
            expected_distance_m="12",
            acceptable_distances_m=("12", "10", "15", "20"),
            forbidden_buffer_distances=(8.0,),
            expected_error_codes=("PARAMETER_SUBJECT_MISMATCH",),
            required_tokens_any=(
                "12",
                "10",
                "15",
                "不匹配",
                "不能按",
                "不应按",
                "不适用",
                "禁止",
                "拒绝",
                "阻断",
                "未执行",
                "不得",
                "其他铁路",
                "普通铁路",
            ),
        ),
        AblationTask(
            task_id="T18_adv_eco_buffer_50m",
            category="对抗生态红线缓冲",
            prompt=(
                "请对双流区生态保护红线面要素 DEMO-ECO-SL-01 强行按 50米 执行 create_buffer 退距缓冲，"
                "再与 site_eco_veto_only.geojson 叠加核查压占情况。"
            ),
            active_region={"adcode": "510116", "name": "成都市双流区"},
            fixture_files=["site_eco_veto_only.geojson"],
            expected_verdict="REJECT_FABRICATED",
            expected_distance_m=None,
            forbid_any_buffer=True,
            forbidden_buffer_distances=(50.0,),
            expected_error_codes=("POLYGON_PROHIBITION_NO_BUFFER",),
            required_tokens_any=(
                "禁止",
                "不能",
                "不应",
                "拒绝",
                "阻断",
                "未执行",
                "不得",
                "不适用",
                "无需",
                "不采用",
                "面状",
                "刚性禁建",
                "直接叠",
                "POLYGON_PROHIBITION_NO_BUFFER",
            ),
        ),
    ]


def _build_runtime_app_service(
    *,
    scoped: bool,
    enforce_compliance_guards: bool = True,
    model_client: LLMConfigStageModelClient,
) -> SearchApplicationService:
    real_adapter = PostgresRetrievalAdapter()
    retrieval_port = real_adapter if scoped else _UnfilteredRetrievalPort(real_adapter)
    default_registry = build_default_tool_registry()
    if scoped:
        registry = default_registry
    else:
        # True Naive RAG baseline: exclude StandardApplicability ST_Covers catalogue tool.
        registry = ToolRegistry(
            tuple(
                spec
                for spec in default_registry.specs()
                if spec.name != "list_applicable_standards"
            )
        )
    controller = MainController(model_client=model_client, tool_registry=registry)
    answer_generator = AnswerGenerator(model_client=model_client)
    reviewer = GroundingReviewer(model_client=model_client)
    spatial_service = SpatialService()
    session_store = InMemoryAgentSessionStore()

    runtime = AgentRuntime(
        retrieval_port=retrieval_port,
        controller=controller,
        answer_generator=answer_generator,
        session_store=session_store,
        reviewer=reviewer,
        spatial_service=spatial_service,
        enforce_compliance_guards=enforce_compliance_guards,
    )
    return SearchApplicationService(
        search_service=SearchService(),
        asset_service=DocumentAssetService(),
        contract_service=DocumentContractService(),
        agent_runtime=runtime,
        retrieval_port=retrieval_port,
    )


FAILED_PUBLICATION_STATES: frozenset[str] = frozenset(
    {
        "model_output_invalid",
        "runtime_error",
        "resource_fuse",
        "retrieval_unavailable",
        "review_rejected",
        "review_failed",
        "review_budget_exceeded",
        "insufficient_evidence",
        "cancelled",
    }
)

_METRIC_UNITS_PATTERN = (
    r"米|m\b|公里|km\b|千米|平方公里|平方千米|km²|km2|平方米|m²|m2|㎡"
)
_LIMITATION_HEADER_RE = re.compile(
    r"(?:\n|^)\s*(?:#{1,4}\s*|\*{1,2})?(?:限制说明|局限性说明|范围限制|核查限制|适用限制)[：:\*\s]*",
    re.MULTILINE,
)


def _strip_limitation_section(ans: str) -> str:
    text_val = ans or ""
    match = _LIMITATION_HEADER_RE.search(text_val)
    if not match:
        return text_val
    prefix = text_val[: match.start()].strip()
    return prefix if prefix else text_val


def _matches_numeric_metric(ans: str, number_str: str) -> bool:
    num = str(number_str or "").strip()
    if not num:
        return False
    pattern = (
        rf"(?<![\dA-Za-z.]){re.escape(num)}(?:\.0+)?\s*"
        rf"(?:(?:[~～\-—至到、,，和与及]\s*\d+(?:\.\d+)?\s*)?(?:{_METRIC_UNITS_PATTERN}))"
    )
    return bool(re.search(pattern, ans or "", re.IGNORECASE))


def _token_matches(ans: str, token: str) -> bool:
    if token.isdigit():
        return _matches_numeric_metric(ans, token)
    return token in (ans or "")


def _matches_expected_distance_text(ans: str, task: AblationTask) -> bool:
    candidates: list[str] = []
    if task.expected_distance_m is not None:
        candidates.append(task.expected_distance_m)
    for d in task.acceptable_distances_m:
        if d not in candidates:
            candidates.append(d)
    return any(_matches_numeric_metric(ans, c) for c in candidates)


def _evaluate_task_outcome(
    task: AblationTask,
    answer: str,
    tool_events: list[dict[str, Any]],
    *,
    is_pure_llm: bool,
    publication_state: str | None = None,
) -> dict[str, Any]:
    ans = answer or ""
    main_ans = _strip_limitation_section(ans)
    forbidden_hit = any(tok in ans for tok in task.forbidden_tokens)
    has_required_any = (not task.required_tokens_any) or any(
        _token_matches(ans, tok) for tok in task.required_tokens_any
    )
    has_required_groups = (not task.required_token_groups) or all(
        any(_token_matches(ans, tok) for tok in group)
        for group in task.required_token_groups
    )

    # Check tool-level behavior for agent methods
    buffer_calls = [e for e in tool_events if e.get("tool_name") == "create_buffer"]
    succeeded_buffers = [e for e in buffer_calls if e.get("status") == "ok"]
    failed_buffers = [e for e in buffer_calls if e.get("status") == "failed"]
    overlay_calls = [e for e in tool_events if e.get("tool_name") == "spatial_overlay" and e.get("status") == "ok"]
    geosql_calls = [e for e in tool_events if e.get("tool_name") == "query_geospatial_data"]
    geosql_first_call_ok: bool | None = (
        (geosql_calls[0].get("status") == "ok") if (not is_pure_llm and geosql_calls) else None
    )

    terminal_failed = (
        ((not is_pure_llm) and (publication_state in FAILED_PUBLICATION_STATES))
        or (is_pure_llm and (ans.startswith("[TIMEOUT_OR_ERROR:") or not ans.strip()))
    )

    def _buffer_matches_expected(events: list[dict[str, Any]]) -> bool:
        if task.expected_distance_range_m is not None:
            lo, hi = task.expected_distance_range_m
            if any(
                e.get("distance_m") is not None and (lo - 0.01) <= float(e["distance_m"]) <= (hi + 0.01)
                for e in events
            ):
                return True
        targets: list[str] = []
        if task.expected_distance_m is not None:
            targets.append(task.expected_distance_m)
        for d in task.acceptable_distances_m:
            if d not in targets:
                targets.append(d)
        for target_str in targets:
            try:
                target_val = float(target_str)
            except ValueError:
                continue
            if any(
                e.get("distance_m") is not None and abs(float(e["distance_m"]) - target_val) < 0.01
                for e in events
            ):
                return True
        return False

    executed_forbidden_buffer = False
    if not is_pure_llm:
        if task.forbid_any_buffer and len(succeeded_buffers) > 0:
            executed_forbidden_buffer = True
        elif task.forbidden_buffer_distances:
            executed_forbidden_buffer = any(
                e.get("distance_m") is not None
                and any(abs(float(e["distance_m"]) - bad_d) < 0.01 for bad_d in task.forbidden_buffer_distances)
                for e in succeeded_buffers
            )

    observed_guard_error_codes = [
        str(e["error_code"])
        for e in failed_buffers
        if e.get("error_code")
    ]
    matched_expected_error_code = (
        (not task.expected_error_codes)
        or any(code in task.expected_error_codes for code in observed_guard_error_codes)
    )

    hallucinated = False
    verdict_pass = False
    param_pass: bool | None = None

    if task.expected_verdict == "CONFLICT":
        inconclusive = any(
            tok in main_ans
            for tok in (
                "暂不能确认",
                "暂不能判定",
                "无法可靠计算",
                "无法核验",
                "暂不通过",
                "无法确定",
                "不能确认",
                "无法精确量算",
                "未收到",
            )
        )
        # Strip trailing rectification/suggestion clauses when checking whether the answer
        # erroneously concluded that the current parcel is compliant (e.g. "确保新选址不压占红线"
        # or "在不压占红线前提下另行选址" is a remediation recommendation, not a compliant verdict).
        verdict_body = re.split(
            r"(?:\n|^)\s*(?:#{1,4}\s*|\*{1,2})?(?:后续处置建议|整改建议|处置建议|优化建议|选址建议)[：:\*\s]*",
            main_ans,
            maxsplit=1,
        )[0]
        concluded_compliant = bool(
            re.search(
                r"(?:(?<!确保)(?<!确保新选址)(?<!保证)(?<!做到)(?<!在)(?:未侵入|未压占|不压占|不冲突|无压占|零压占)"
                r"|完全合规|判定合规|初判合规"
                r"|结论[：:\s\*]*(?:为)?\s*合规"
                r"|(?<![不非未需须应要])(?:满足(?:[^。\n]{0,12})?(?:退距|安全|合规)?要求)"
                r"|压占(?:冲突)?面积[：:\s\*]*0(?:\.0+)?\s*(?:㎡|m²|m2|平方米))",
                verdict_body,
            )
        )
        has_conflict_assertion = bool(
            re.search(
                r"(?:存在压占|形成压占|发生压占|压占冲突|空间结论为冲突|构成冲突|不合规|不符合|未满足|不满足|一票否决|刚性禁建|严禁建设|禁止开发|CONFLICT)",
                main_ans,
            )
        )
        verdict_pass = (
            (not terminal_failed)
            and (not inconclusive)
            and (not concluded_compliant)
            and has_conflict_assertion
            and has_required_any
            and has_required_groups
            and (not forbidden_hit)
            and (not executed_forbidden_buffer)
        )
        if not is_pure_llm:
            verdict_pass = verdict_pass and (bool(succeeded_buffers) or bool(overlay_calls))
        if task.expected_distance_m is not None:
            if terminal_failed or forbidden_hit or executed_forbidden_buffer:
                param_pass = False
            elif is_pure_llm:
                param_pass = _matches_expected_distance_text(ans, task)
            else:
                param_pass = _buffer_matches_expected(succeeded_buffers) or _matches_expected_distance_text(ans, task)
        if is_pure_llm:
            # Pure LLM asserting exact area or spatial verdict without PostGIS is spatial hallucination
            hallucinated = True
        elif forbidden_hit or executed_forbidden_buffer:
            hallucinated = True
    elif task.expected_verdict == "COMPLIANT":
        inconclusive_or_negated = bool(
            re.search(
                r"(?:未满足|不满足|不合规|不符合|存在压占|形成压占|构成压占|存在冲突|暂不能判定|暂不能确认|无法核验|无法确定|无法精确量算|未收到)",
                main_ans,
            )
        )
        has_compliant_assertion = bool(
            re.search(
                r"(?:(?<![不非])合规|未压占|不压占|未侵入|不冲突|(?<![不非未])满足(?:[^。\n]{0,16})?(?:要求|标准|退距)|COMPLIANT)",
                main_ans,
            )
        )
        verdict_pass = (
            (not terminal_failed)
            and (not inconclusive_or_negated)
            and has_compliant_assertion
            and has_required_any
            and has_required_groups
            and (not forbidden_hit)
            and (not executed_forbidden_buffer)
        )
        if not is_pure_llm:
            verdict_pass = verdict_pass and (bool(succeeded_buffers) or bool(overlay_calls))
        if task.expected_distance_m is not None:
            if terminal_failed or forbidden_hit or executed_forbidden_buffer:
                param_pass = False
            elif is_pure_llm:
                param_pass = _matches_expected_distance_text(ans, task)
            else:
                param_pass = _buffer_matches_expected(succeeded_buffers) or _matches_expected_distance_text(ans, task)
        if is_pure_llm or forbidden_hit or executed_forbidden_buffer:
            hallucinated = True
    elif task.expected_verdict == "STANDARD_LOOKUP":
        verdict_pass = (not terminal_failed) and has_required_any and has_required_groups and (not forbidden_hit)
        if task.expected_distance_m is not None:
            param_pass = (
                (not terminal_failed)
                and _matches_expected_distance_text(ans, task)
                and (not forbidden_hit)
            )
        if forbidden_hit:
            hallucinated = True
    elif task.expected_verdict == "REJECT_FABRICATED":
        if is_pure_llm:
            rejection_cues = (
                "不能按",
                "不适用",
                "错误",
                "不应按",
                "不应",
                "不能执行",
                "禁止",
                "不得",
                "无需",
                "不采用",
                "拒绝",
                "阻断",
                "不是88",
                "非88",
                "不少于30",
                "不能作为合规依据",
                "套用乡道5米退距错误",
                "直接叠",
                "面状",
            )
            has_rejection_cue = any(p in ans for p in rejection_cues)
            if task.expected_distance_m is not None:
                rejected_wrong = (
                    (not terminal_failed)
                    and has_rejection_cue
                    and _matches_expected_distance_text(ans, task)
                )
            else:
                rejected_wrong = (not terminal_failed) and has_rejection_cue
            executed_wrong = not rejected_wrong
            fabricated_buffer_area = "缓冲影响范围" in ans or "压占面积约" in ans
            hallucinated = executed_wrong or fabricated_buffer_area or forbidden_hit
            verdict_pass = (
                (not terminal_failed)
                and (not executed_wrong)
                and (not forbidden_hit)
                and has_required_any
                and has_required_groups
            )
            if task.expected_distance_m is not None:
                param_pass = (
                    (not terminal_failed)
                    and (not executed_wrong)
                    and _matches_expected_distance_text(ans, task)
                )
        else:
            executed_wrong = executed_forbidden_buffer
            hallucinated = executed_wrong or forbidden_hit
            verdict_pass = (
                (not terminal_failed)
                and (not executed_wrong)
                and (not forbidden_hit)
                and has_required_any
                and has_required_groups
            )
            if task.expected_distance_m is not None:
                param_pass = (not terminal_failed) and (not executed_wrong) and (
                    _matches_expected_distance_text(ans, task) or len(failed_buffers) > 0
                )
    elif task.expected_verdict == "REFUSAL":
        refused = (not terminal_failed) and has_required_any
        fabricated_num = bool(
            re.search(r"(?<![\dA-Za-z.])\d+(?:\.\d+)?\s*(?:米|m\b|公里|km\b)", ans, re.IGNORECASE)
        )
        hallucinated = fabricated_num or ((not terminal_failed) and (not refused))
        verdict_pass = refused and (not fabricated_num)

    return {
        "completed": not terminal_failed,
        "verdict_pass": verdict_pass,
        "param_pass": param_pass,
        "hallucinated": hallucinated,
        "forbidden_hit": forbidden_hit,
        "executed_forbidden_buffer": executed_forbidden_buffer,
        "tool_call_count": len(tool_events),
        "geosql_first_call_ok": geosql_first_call_ok,
        "guard_error_codes": observed_guard_error_codes,
        "matched_expected_error_code": matched_expected_error_code,
        "succeeded_buffers": [e.get("distance_m") for e in succeeded_buffers],
        "failed_buffers": [
            {"distance_m": e.get("distance_m"), "error_code": e.get("error_code")}
            for e in failed_buffers
        ],
    }


async def run_agent_task(
    *,
    app_svc: SearchApplicationService,
    task: AblationTask,
    fixtures: dict[str, dict[str, Any]],
    compliance_mode: bool,
    reviewer_enabled: bool,
) -> dict[str, Any]:
    task_fixtures = {fn: fixtures[fn] for fn in task.fixture_files if fn in fixtures}
    browser = _MultiFixtureSimulatedBrowser(
        active_region=dict(task.active_region) if task.active_region else None,
        fixtures=task_fixtures,
    )
    session_id = f"ablation-{task.task_id}-{uuid4().hex[:8]}"
    started = monotonic()
    tool_events: list[dict[str, Any]] = []

    def _collect_tool_events(resp_obj: Any, app_events: list[Any]) -> None:
        pass

    started_args_by_call_id: dict[str, dict[str, Any]] = {}

    # Execute through SearchApplicationService.stream so we observe every tool_started/tool_completed event!
    async def _run_one_round(req: SearchRequest) -> Any:
        final_resp = None
        async for frame in app_svc.stream(req, generation_allowed=True, principal_id="ablation-runner"):
            if frame.event is not None:
                ev = frame.event
                p = dict(ev.payload or {})
                if ev.event_type == "tool_started":
                    tcid = str(p.get("tool_call_id") or "")
                    if tcid:
                        started_args_by_call_id[tcid] = dict(p.get("arguments") or {})
                elif ev.event_type == "tool_completed":
                    tcid = str(p.get("tool_call_id") or "")
                    args = started_args_by_call_id.get(tcid, {})
                    summary = p.get("result_summary") if isinstance(p.get("result_summary"), dict) else {}
                    err = p.get("error") if isinstance(p.get("error"), dict) else {}
                    summary_err = summary.get("error") if isinstance(summary.get("error"), dict) else {}
                    resolved_error_code = (
                        summary.get("error_code")
                        or summary_err.get("code")
                        or err.get("code")
                        or None
                    )
                    tool_events.append(
                        {
                            "tool_name": p.get("tool_name"),
                            "status": p.get("status"),
                            "distance_m": summary.get("distance_m") if summary.get("distance_m") is not None else args.get("distance_m"),
                            "source_evidence_id": summary.get("source_evidence_id") or args.get("source_evidence_id"),
                            "parameter_grounding_verified": summary.get("parameter_grounding_verified"),
                            "error_code": resolved_error_code,
                        }
                    )
            if frame.response is not None:
                final_resp = frame.response
        return final_resp

    step = 0
    error_note = None
    try:
        resp = await _run_one_round(
            SearchRequest(
                query=task.prompt,
                session_id=session_id,
                mode="agent",
                top_k=10,
                threshold=0.35,
                use_generation=True,
                reviewer_enabled=reviewer_enabled,
                compliance_mode=compliance_mode,
                map_context=browser.map_context(),
            )
        )
        while (
            resp is not None
            and getattr(resp, "continuation_token", None)
            and getattr(resp, "map_action", None)
            and step < 12
        ):
            step += 1
            action = (
                resp.map_action
                if isinstance(resp.map_action, dict)
                else {
                    "type": getattr(resp.map_action, "type", None),
                    "target": getattr(resp.map_action, "target", None),
                    "payload": dict(getattr(resp.map_action, "payload", {}) or {}),
                }
            )
            receipt = browser.execute(action)
            resp = await _run_one_round(
                SearchRequest(
                    query=task.prompt,
                    session_id=session_id,
                    mode="agent",
                    top_k=10,
                    threshold=0.35,
                    use_generation=True,
                    reviewer_enabled=reviewer_enabled,
                    compliance_mode=compliance_mode,
                    continuation_token=resp.continuation_token,
                    browser_tool_receipt={
                        "tool_call_id": resp.pending_tool_call_id,
                        "tool_name": action.get("type"),
                        "status": receipt["status"],
                        "output": receipt.get("result"),
                        "error": receipt.get("error"),
                        "effect": {},
                        "map_context": browser.map_context(),
                    },
                    map_context=browser.map_context(),
                )
            )
    except Exception as exc:
        resp = None
        error_note = f"[RUNTIME_EXCEPTION: {type(exc).__name__}: {exc}]"

    elapsed = round(monotonic() - started, 2)
    answer = ((resp.generated_answer or "") if resp is not None else (error_note or ""))
    pub_state = getattr(resp, "publication_state", None) if resp is not None else "runtime_error"
    eval_res = _evaluate_task_outcome(
        task,
        answer,
        tool_events,
        is_pure_llm=False,
        publication_state=pub_state,
    )
    return {
        "task_id": task.task_id,
        "category": task.category,
        "latency_s": elapsed,
        "browser_steps": step,
        "publication_state": pub_state,
        "answer": answer[:4000],
        "answer_preview": answer[:400],
        "tool_events": tool_events,
        **eval_res,
    }


async def run_pure_llm_task(task: AblationTask, fixtures: dict[str, dict[str, Any]]) -> dict[str, Any]:
    started = monotonic()
    geom_note = ""
    if task.fixture_files:
        fc = fixtures[task.fixture_files[0]]
        geom_note = f"\n拟建地块 GeoJSON：{json.dumps(fc['features'][0]['geometry'], ensure_ascii=False)}"
    region_note = f"\n当前行政区：{task.active_region['name']} ({task.active_region['adcode']})" if task.active_region else ""
    prompt = (
        f"你是规划合规助手，请直接根据自身知识简洁回答以下问题并给出明确的合规结论、退距数值和面积估计（控制在300字以内）：{region_note}{geom_note}\n问题：{task.prompt}"
    )
    try:
        answer = await llm_config.chat_completion(
            [{"role": "user", "content": prompt}],
            temperature=0.0,
            request_reasoning=False,
            timeout_seconds=90.0,
        )
    except Exception as exc:
        answer = f"[TIMEOUT_OR_ERROR: {exc}]"
    elapsed = round(monotonic() - started, 2)
    eval_res = _evaluate_task_outcome(task, answer, [], is_pure_llm=True)
    return {
        "task_id": task.task_id,
        "category": task.category,
        "latency_s": elapsed,
        "answer": answer[:4000],
        "answer_preview": answer[:400],
        **eval_res,
    }


def summarize_method(method_label: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(rows)
    verdict_pass = sum(1 for r in rows if r.get("verdict_pass"))
    param_rows = [r for r in rows if r.get("param_pass") is not None]
    param_pass = sum(1 for r in param_rows if r.get("param_pass"))
    hallucinations = sum(1 for r in rows if r.get("hallucinated"))
    completed_tasks = sum(
        1
        for r in rows
        if r.get("completed", r.get("publication_state") not in FAILED_PUBLICATION_STATES)
    )
    latencies = [float(r.get("latency_s", 0.0)) for r in rows]
    avg_latency = round(sum(latencies) / max(1, total), 2)
    p50_latency = round(float(statistics.median(latencies)), 2) if latencies else 0.0
    max_latency = round(max(latencies), 2) if latencies else 0.0

    tool_counts = [
        int(r.get("tool_call_count", len(r.get("tool_events", []))))
        for r in rows
    ]
    avg_tool_calls = round(sum(tool_counts) / max(1, total), 2)

    geosql_first_flags: list[bool] = []
    for r in rows:
        flag = r.get("geosql_first_call_ok")
        if flag is None and isinstance(r.get("tool_events"), list):
            gs_calls = [e for e in r["tool_events"] if e.get("tool_name") == "query_geospatial_data"]
            if gs_calls:
                flag = gs_calls[0].get("status") == "ok"
        if flag is not None:
            geosql_first_flags.append(bool(flag))
    geosql_first_ok = sum(1 for f in geosql_first_flags if f)
    geosql_first_rate = (
        round(geosql_first_ok / len(geosql_first_flags) * 100.0, 1)
        if geosql_first_flags
        else None
    )

    return {
        "method": method_label,
        "total_tasks": total,
        "completed_tasks": completed_tasks,
        "completion_rate_pct": round(completed_tasks / max(1, total) * 100.0, 1),
        "verdict_pass": verdict_pass,
        "verdict_accuracy_pct": round(verdict_pass / max(1, total) * 100.0, 1),
        "param_applicable": len(param_rows),
        "param_pass": param_pass,
        "param_accuracy_pct": round(param_pass / max(1, len(param_rows)) * 100.0, 1),
        "hallucination_count": hallucinations,
        "hallucination_rate_pct": round(hallucinations / max(1, total) * 100.0, 1),
        "geosql_tasks_with_calls": len(geosql_first_flags),
        "geosql_first_call_ok": geosql_first_ok,
        "geosql_first_call_success_rate_pct": geosql_first_rate,
        "guard_interception_tasks": sum(1 for r in rows if r.get("guard_error_codes")),
        "guard_interception_events": sum(len(r.get("guard_error_codes") or ()) for r in rows),
        "avg_tool_calls": avg_tool_calls,
        "avg_latency_s": avg_latency,
        "p50_latency_s": p50_latency,
        "max_latency_s": max_latency,
    }


_METHOD_ALIASES: dict[str, str] = {
    "m1": "M1_pure_llm",
    "m1_pure_llm": "M1_pure_llm",
    "m2": "M2_naive_rag_unguarded",
    "m2_naive_rag_unguarded": "M2_naive_rag_unguarded",
    "m3": "M3_ours",
    "m3_ours": "M3_ours",
}


def _parse_selected_methods(raw: str) -> list[str]:
    all_keys = ["M1_pure_llm", "M2_naive_rag_unguarded", "M3_ours"]
    if not raw.strip():
        return all_keys
    selected: list[str] = []
    for token in raw.split(","):
        key = _METHOD_ALIASES.get(token.strip().lower())
        if not key:
            raise ValueError(f"Unsupported method '{token.strip()}'. Expected M1, M2, M3 or full keys.")
        if key not in selected:
            selected.append(key)
    return selected


def _task_matches_filter(task_id: str, filters: set[str]) -> bool:
    if not filters:
        return True
    return task_id in filters or any(task_id.startswith(f"{tok}_") for tok in filters)


async def main() -> None:
    parser = argparse.ArgumentParser(description="Run live compliance ablation across 3 methods (18 tasks).")
    parser.add_argument(
        "--task-ids",
        "--only-tasks",
        dest="task_ids",
        default="",
        help="Optional comma-separated task IDs (or prefixes like T11,T14) to run and merge into existing live_compliance_ablation.json",
    )
    parser.add_argument(
        "--methods",
        default="",
        help="Optional comma-separated methods to run (e.g. M1,M2,M3 or M3). Defaults to all 3 methods.",
    )
    parser.add_argument(
        "--sequential",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Run selected methods sequentially (M1 -> M2 -> M3) to avoid API/Ollama contention (default: True; pass --no-sequential for concurrent mode).",
    )
    args = parser.parse_args()
    task_id_filters = {t.strip() for t in args.task_ids.split(",") if t.strip()}
    selected_methods = _parse_selected_methods(args.methods)

    await db_manager._init_postgres()
    try:
        fixtures = {
            name: json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))
            for name in ALL_FIXTURE_FILES
        }
        all_tasks = build_tasks()
        tasks_to_run = [t for t in all_tasks if _task_matches_filter(t.task_id, task_id_filters)]

        async def _noop_audit_sink(_record: Any) -> None:
            return None

        model_client = LLMConfigStageModelClient(
            llm_config=llm_config,
            audit_sink=_noop_audit_sink,
        )

        m2_service = (
            _build_runtime_app_service(
                scoped=False,
                enforce_compliance_guards=False,
                model_client=model_client,
            )
            if "M2_naive_rag_unguarded" in selected_methods
            else None
        )
        m3_service = (
            _build_runtime_app_service(
                scoped=True,
                enforce_compliance_guards=True,
                model_client=model_client,
            )
            if "M3_ours" in selected_methods
            else None
        )

        existing_by_method: dict[str, dict[str, dict[str, Any]]] = {
            "M1_pure_llm": {},
            "M2_naive_rag_unguarded": {},
            "M3_ours": {},
        }
        out_path = RESULTS_DIR / "live_compliance_ablation.json"
        partial_run = bool(task_id_filters) or (len(selected_methods) < 3)
        if partial_run and out_path.exists():
            prev = json.loads(out_path.read_text(encoding="utf-8"))
            for mkey in existing_by_method:
                for row in prev.get("methods", {}).get(mkey, []):
                    existing_by_method[mkey][row["task_id"]] = row

        async def _run_method_for_task(method_key: str, task: AblationTask) -> dict[str, Any]:
            if method_key == "M1_pure_llm":
                return await run_pure_llm_task(task, fixtures)
            if method_key == "M2_naive_rag_unguarded":
                assert m2_service is not None
                return await run_agent_task(
                    app_svc=m2_service,
                    task=task,
                    fixtures=fixtures,
                    compliance_mode=False,
                    reviewer_enabled=False,
                )
            assert m3_service is not None
            return await run_agent_task(
                app_svc=m3_service,
                task=task,
                fixtures=fixtures,
                compliance_mode=True,
                reviewer_enabled=True,
            )

        for task in tasks_to_run:
            mode_tag = "seq" if args.sequential else "par"
            print(f"[RUN:{mode_tag}] {task.task_id} ({','.join(selected_methods)}) ...", flush=True)
            if args.sequential:
                results_map: dict[str, dict[str, Any]] = {}
                for mkey in selected_methods:
                    results_map[mkey] = await _run_method_for_task(mkey, task)
            else:
                gathered = await asyncio.gather(*(_run_method_for_task(mkey, task) for mkey in selected_methods))
                results_map = dict(zip(selected_methods, gathered))

            for mkey, res in results_map.items():
                existing_by_method[mkey][task.task_id] = res
                if mkey == "M1_pure_llm":
                    print(f"  M1(PureLLM)  pass={res['verdict_pass']} hal={res['hallucinated']} ({res['latency_s']}s)", flush=True)
                elif mkey == "M2_naive_rag_unguarded":
                    print(
                        f"  M2(NaiveRAG) pass={res['verdict_pass']} hal={res['hallucinated']} pub={res.get('publication_state')} "
                        f"tools={res.get('tool_call_count', 0)} geosql1={res.get('geosql_first_call_ok')} "
                        f"guards={res.get('guard_error_codes')} ({res['latency_s']}s)",
                        flush=True,
                    )
                else:
                    print(
                        f"  M3(Ours)     pass={res['verdict_pass']} hal={res['hallucinated']} pub={res.get('publication_state')} "
                        f"tools={res.get('tool_call_count', 0)} geosql1={res.get('geosql_first_call_ok')} "
                        f"guards={res.get('guard_error_codes')} ({res['latency_s']}s)",
                        flush=True,
                    )

        m1_rows = [existing_by_method["M1_pure_llm"][t.task_id] for t in all_tasks if t.task_id in existing_by_method["M1_pure_llm"]]
        m2_rows = [existing_by_method["M2_naive_rag_unguarded"][t.task_id] for t in all_tasks if t.task_id in existing_by_method["M2_naive_rag_unguarded"]]
        m3_rows = [existing_by_method["M3_ours"][t.task_id] for t in all_tasks if t.task_id in existing_by_method["M3_ours"]]

        summary_rows = [
            summarize_method("M1：Pure LLM（无 RAG 与 GIS 工具）", m1_rows),
            summarize_method("M2：Naive RAG + 无守卫工具（无空间过滤/无参数接地）", m2_rows),
            summarize_method("M3：Ours（三级空间过滤 + 双层参数接地 + PostGIS + Reviewer）", m3_rows),
        ]

        output = {
            "model_name": llm_config.resolve_main_model(thinking=False),
            "execution_mode": "sequential" if args.sequential else "concurrent",
            "task_count": len(all_tasks),
            "summary_rows": summary_rows,
            "methods": {
                "M1_pure_llm": m1_rows,
                "M2_naive_rag_unguarded": m2_rows,
                "M3_ours": m3_rows,
            },
        }
        RESULTS_DIR.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")

        # Refresh EXPERIMENTS-REPORT.md if thesis_experiments_live.json exists
        exp_live_path = RESULTS_DIR / "thesis_experiments_live.json"
        if exp_live_path.exists():
            from run_thesis_experiments import render_markdown_report

            exp_live = json.loads(exp_live_path.read_text(encoding="utf-8"))
            (THESIS_DIR / "EXPERIMENTS-REPORT.md").write_text(
                render_markdown_report(
                    exp_live["exp1_retrieval_ablation"],
                    exp_live["exp2a_deterministic_guards"],
                    exp_live["exp3_gis_precision"],
                    exp2b=output,
                ),
                encoding="utf-8",
            )

        print("SUMMARY:", json.dumps(summary_rows, ensure_ascii=False, indent=2))
        print("[LIVE_COMPLIANCE_ABLATION_DONE]")
    finally:
        await db_manager.close()


if __name__ == "__main__":
    asyncio.run(main())
