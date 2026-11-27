"""Deterministic execution boundary for Controller-selected Agent tools."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from time import monotonic
from typing import Any, Callable, Mapping

from app.services.agent.evidence import EvidenceLedger
from app.services.agent.geometry_store import GeometryRefStore
from app.services.agent.parameter_grounding import verify_distance_grounded_in_evidence
from app.services.agent.tool_policy import (
    ToolExecutionContext,
    ToolPolicy,
    ToolPolicyViolation,
)
from app.services.agent.tools import ToolRegistry, build_default_tool_registry
from app.services.geosql import GeoQueryCompiler, GeoQueryExecutor, GeoQueryPlan
from app.models.search_models import MetadataFilter, SpatialFilter
from app.services.rag.contracts import RetrievalPort, RetrievalQuery, StandardScopeConstraint
from app.services.standard_applicability import StandardApplicabilityService
from app.services.spatial_service import RegionAmbiguityError, RegionNotFoundError


class ToolExecutionError(ValueError):
    """Raised when a tool call violates its explicit input contract."""


class ResourceFuseExceeded(RuntimeError):
    """Raised when a physical runtime safety limit has been exhausted."""


class RetrievalUnavailableError(RuntimeError):
    """Raised when every retrieval channel attempted for a tool call is unavailable."""


class RegionSelectionAmbiguous(ToolExecutionError):
    """Structured region ambiguity that must be resolved by Runtime clarify flow."""

    def __init__(self, *, region_name: str, candidates: list[dict[str, Any]]) -> None:
        self.region_name = region_name
        self.candidates = tuple(dict(item) for item in candidates)
        super().__init__(f"administrative region is ambiguous: {region_name}")


class RegionSelectionNotFound(ToolExecutionError):
    """Structured region resolution failure; no browser side effect was emitted."""


class _InvalidGeometryRefError(KeyError):
    """Internal error indicating a geometry_ref handle was not found in GeometryRefStore."""

    def __init__(self, geometry_ref: str) -> None:
        self.geometry_ref = geometry_ref
        super().__init__(geometry_ref)


@dataclass(frozen=True, slots=True)
class ToolCall:
    tool_call_id: str
    name: str
    arguments: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ToolObservation:
    tool_call_id: str
    tool_name: str
    status: str
    payload: Mapping[str, Any]
    is_terminal: bool = False


@dataclass(frozen=True, slots=True)
class RetrievalRequestConstraints:
    top_k: int = 10
    threshold: float = 0.7
    search_mode: str = "hybrid"
    use_rerank: bool = True
    metadata_filter: MetadataFilter | None = None
    spatial_filter: SpatialFilter | None = None


class ResourceFuse:
    """Physical guardrail shared by all Controller steps and tool types.

    This deliberately has no retrieval-specific counter. The fuse protects
    runtime resources; it does not decide whether further retrieval is useful.
    """

    def __init__(
        self,
        *,
        max_steps: int,
        max_elapsed_seconds: float,
        initial_steps: int = 0,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        if max_steps <= 0:
            raise ValueError("max_steps must be positive")
        if max_elapsed_seconds <= 0:
            raise ValueError("max_elapsed_seconds must be positive")
        if initial_steps < 0 or initial_steps > max_steps:
            raise ValueError("initial_steps must be between 0 and max_steps")
        self.max_steps = max_steps
        self.max_elapsed_seconds = max_elapsed_seconds
        self._clock = clock
        self._started_at = clock()
        self._steps = initial_steps

    @property
    def steps(self) -> int:
        return self._steps

    @property
    def deadline_at(self) -> float:
        return self._started_at + self.max_elapsed_seconds

    @property
    def remaining_seconds(self) -> float:
        return max(0.0, self.deadline_at - self._clock())

    @property
    def remaining_steps(self) -> int:
        return max(0, self.max_steps - self._steps)

    def consume_step(self, *, tool_name: str) -> None:
        self.ensure_within_limits()
        if self._steps >= self.max_steps:
            raise ResourceFuseExceeded(
                f"RESOURCE_FUSE: max controller/tool steps exceeded before {tool_name}"
            )
        self._steps += 1

    def ensure_within_limits(self) -> None:
        elapsed = self._clock() - self._started_at
        if elapsed > self.max_elapsed_seconds:
            raise ResourceFuseExceeded("RESOURCE_FUSE: max elapsed runtime exceeded")


class ToolRuntime:
    def __init__(
        self,
        *,
        retrieval_port: RetrievalPort,
        evidence_ledger: EvidenceLedger,
        registry: ToolRegistry | None = None,
        resource_fuse: ResourceFuse | None = None,
        retrieval_constraints: RetrievalRequestConstraints | None = None,
        standard_scope: StandardScopeConstraint | None = None,
        standard_applicability_service: Any | None = None,
        spatial_service: Any | None = None,
        geosql_compiler: Any | None = None,
        geosql_executor: Any | None = None,
        execution_context: ToolExecutionContext | None = None,
        policy: ToolPolicy | None = None,
        geometry_store: GeometryRefStore | None = None,
    ) -> None:
        self.retrieval_port = retrieval_port
        self.evidence_ledger = evidence_ledger
        self.registry = registry or build_default_tool_registry()
        self.resource_fuse = resource_fuse
        self.retrieval_constraints = retrieval_constraints or RetrievalRequestConstraints()
        self.standard_scope = standard_scope
        self.standard_applicability_service = standard_applicability_service or StandardApplicabilityService()
        self.spatial_service = spatial_service
        self.geosql_compiler = geosql_compiler or GeoQueryCompiler()
        self.geosql_executor = geosql_executor or GeoQueryExecutor()
        self.execution_context = execution_context or ToolExecutionContext()
        self.policy = policy or ToolPolicy()
        self.geometry_store = geometry_store or GeometryRefStore()

    def validate_call(self, *, call: ToolCall) -> ToolCall:
        """Return the one canonical schema-validated call used by events and execution."""
        from app.services.agent.tools import CONTROL_ACTION_NAMES
        if call.name in CONTROL_ACTION_NAMES:
            raise ToolExecutionError(f"'{call.name}' is a control action, not an executable tool")

        try:
            spec = self.registry.get(call.name)
            self.policy.authorize(
                spec=spec,
                tool_call_id=call.tool_call_id,
                context=self.execution_context,
            )
        except (KeyError, ToolPolicyViolation) as exc:
            raise ToolExecutionError(str(exc)) from exc

        try:
            arguments = self.registry.validate(call.name, call.arguments)
        except (KeyError, ValueError) as exc:
            raise ToolExecutionError(str(exc)) from exc

        return ToolCall(
            tool_call_id=call.tool_call_id,
            name=call.name,
            arguments=arguments,
        )

    async def execute(self, *, turn_id: str, call: ToolCall) -> ToolObservation:
        return await self.execute_validated(turn_id=turn_id, call=self.validate_call(call=call))

    async def execute_validated(self, *, turn_id: str, call: ToolCall) -> ToolObservation:
        """Execute a call already returned by validate_call without revalidating it."""
        from app.services.agent.tools import CONTROL_ACTION_NAMES
        if call.name in CONTROL_ACTION_NAMES:
            raise ToolExecutionError("control action is not an executable tool")
        try:
            self.policy.authorize(
                spec=self.registry.get(call.name),
                tool_call_id=call.tool_call_id,
                context=self.execution_context,
            )
            timeout_seconds = self.policy.effective_timeout_seconds(
                spec=self.registry.get(call.name),
                runtime_remaining_seconds=(self.resource_fuse.remaining_seconds if self.resource_fuse else None),
            )
        except (KeyError, ToolPolicyViolation) as exc:
            raise ToolExecutionError(str(exc)) from exc

        if self.resource_fuse is not None:
            self.resource_fuse.consume_step(tool_name=call.name)

        try:
            observation = await asyncio.wait_for(
                self._execute_validated(turn_id=turn_id, call=call),
                timeout=timeout_seconds,
            )
        except asyncio.TimeoutError as exc:
            raise ToolExecutionError(
                f"TOOL_TIMEOUT: '{call.name}' exceeded {timeout_seconds:.3f}s"
            ) from exc

        if observation.status == "browser_execution_required":
            payload = dict(observation.payload)
            map_action = dict(payload.get("map_action") or {})
            map_action["timeout_seconds"] = timeout_seconds
            payload["map_action"] = map_action
            observation = ToolObservation(
                tool_call_id=observation.tool_call_id,
                tool_name=observation.tool_name,
                status=observation.status,
                payload=payload,
                is_terminal=observation.is_terminal,
            )

        if self.resource_fuse is not None:
            self.resource_fuse.ensure_within_limits()
        return observation

    async def _execute_validated(self, *, turn_id: str, call: ToolCall) -> ToolObservation:
        if call.name == "retrieve_kb":
            observation = await self._retrieve_kb(turn_id=turn_id, call=call)
        elif call.name == "list_applicable_standards":
            observation = await self._list_applicable_standards(turn_id=turn_id, call=call)
        elif call.name == "search_evidence_memory":
            observation = self._search_evidence_memory(turn_id=turn_id, call=call)
        elif call.name == "reuse_evidence":
            observation = self._reuse_evidence(turn_id=turn_id, call=call)
        elif call.name in {
            "import_vector_dataset",
            "set_layer_visibility",
            "set_vector_style",
            "fit_vector_layer",
            "locate_map",
            "inspect_layer_features",
            "get_feature_geometry",
            "render_geojson_layer",
        }:
            observation = self._browser_action(call=call)
        elif call.name == "select_region":
            observation = await self._select_region(call=call)
        elif call.name in {"query_spatial_relation", "spatial_overlay", "create_buffer"}:
            observation = await self._spatial_operation(turn_id=turn_id, call=call)
        elif call.name == "query_geospatial_data":
            observation = await self._geosql_operation(turn_id=turn_id, call=call)
        else:  # pragma: no cover - registry.get() already rejects this branch.
            raise KeyError(f"unknown tool: {call.name}")
        return observation

    async def _list_applicable_standards(self, *, turn_id: str, call: ToolCall) -> ToolObservation:
        if self.standard_scope is None:
            return ToolObservation(
                tool_call_id=call.tool_call_id,
                tool_name=call.name,
                status="failed",
                payload={"error": "active_region is required"},
            )
        result = await self.standard_applicability_service.list_applicable_standards(
            scope=self.standard_scope,
            query=call.arguments.get("query"),
            limit=int(call.arguments.get("limit", 50)),
            cursor=call.arguments.get("cursor"),
        )
        evidence = self.evidence_ledger.add_observation(
            turn_id=turn_id,
            source="standard_catalogue",
            observation_key=call.tool_call_id,
            title=f"Applicable standards for {self.standard_scope.region_name}",
            payload=result,
        )
        return ToolObservation(
            tool_call_id=call.tool_call_id,
            tool_name=call.name,
            status="ok",
            payload={**result, "evidence_id": evidence.evidence_id},
        )

    async def _select_region(self, *, call: ToolCall) -> ToolObservation:
        if self.spatial_service is None:
            return ToolObservation(
                tool_call_id=call.tool_call_id,
                tool_name=call.name,
                status="failed",
                payload={"error": "spatial service is unavailable"},
            )
        region_name = str(call.arguments.get("region_name") or "").strip() or None
        supplied_adcode = str(call.arguments.get("adcode") or "").strip() or None
        try:
            resolved = await self.spatial_service.resolve_region(
                # When both are present, the human-readable region name remains
                # authoritative.  The model-provided adcode is only a claim that
                # must agree with the canonical database resolution below.
                adcode=None if region_name else supplied_adcode,
                region_name=region_name,
            )
        except RegionAmbiguityError as exc:
            raise RegionSelectionAmbiguous(
                region_name=exc.region_name,
                candidates=exc.candidates,
            ) from exc
        except RegionNotFoundError as exc:
            raise RegionSelectionNotFound(str(exc)) from exc
        resolved_adcode = str(resolved["adcode"])
        if supplied_adcode and region_name and supplied_adcode != resolved_adcode:
            return ToolObservation(
                tool_call_id=call.tool_call_id,
                tool_name=call.name,
                status="failed",
                payload={
                    "error_code": "REGION_IDENTITY_MISMATCH",
                    "supplied_adcode": supplied_adcode,
                    "resolved_adcode": resolved_adcode,
                    "region_name": str(resolved["region_name"]),
                },
                is_terminal=False,
            )
        return ToolObservation(
            tool_call_id=call.tool_call_id,
            tool_name=call.name,
            status="browser_execution_required",
            payload={
                "map_action": {
                    "type": "select_region",
                    "target": "browser_map",
                    "payload": {
                        "adcode": resolved_adcode,
                        "name": str(resolved["region_name"]),
                    },
                }
            },
            is_terminal=True,
        )

    def _resolve_geometry_ref(self, geometry_ref: str) -> dict[str, Any]:
        try:
            return self.geometry_store.get(str(geometry_ref))
        except KeyError as exc:
            raise _InvalidGeometryRefError(str(geometry_ref)) from exc

    def _resolve_spatial_operand(self, operand: Mapping[str, Any]) -> dict[str, Any]:
        geometry_ref = operand.get("geometry_ref")
        if geometry_ref is not None:
            return {"geometry": self._resolve_geometry_ref(str(geometry_ref))}
        return dict(operand)

    @staticmethod
    def _invalid_geometry_ref_observation(*, call: ToolCall, geometry_ref: str) -> ToolObservation:
        return ToolObservation(
            tool_call_id=call.tool_call_id,
            tool_name=call.name,
            status="failed",
            payload={
                "error": f"geometry_ref '{geometry_ref}' does not exist in the current geometry store",
                "error_code": "INVALID_GEOMETRY_REF",
            },
        )

    def _browser_action(self, *, call: ToolCall) -> ToolObservation:
        action_payload = dict(call.arguments)
        if call.name == "render_geojson_layer" and action_payload.get("geometry_ref") is not None:
            geom_ref = str(action_payload["geometry_ref"])
            try:
                action_payload["geojson"] = self._resolve_geometry_ref(geom_ref)
            except _InvalidGeometryRefError as exc:
                return self._invalid_geometry_ref_observation(
                    call=call,
                    geometry_ref=exc.geometry_ref,
                )
        return ToolObservation(
            tool_call_id=call.tool_call_id,
            tool_name=call.name,
            status="browser_execution_required",
            payload={
                "map_action": {
                    "type": call.name,
                    "target": "browser_map",
                    "payload": action_payload,
                }
            },
            is_terminal=True,
        )

    async def _retrieve_kb(self, *, turn_id: str, call: ToolCall) -> ToolObservation:
        query_text = str(call.arguments["query"]).strip()
        constraints = self.retrieval_constraints

        result = await self.retrieval_port.retrieve(
            RetrievalQuery(
                query_text=query_text,
                top_k=constraints.top_k,
                threshold=constraints.threshold,
                search_mode=constraints.search_mode,
                use_rerank=constraints.use_rerank,
                metadata_filter=constraints.metadata_filter,
                spatial_filter=constraints.spatial_filter,
                standard_scope=self.standard_scope,
            )
        )
        if result.diagnostics.is_fully_unavailable:
            channels = ", ".join(result.diagnostics.unavailable_channels)
            raise RetrievalUnavailableError(
                f"RETRIEVAL_UNAVAILABLE: all attempted channels unavailable ({channels})"
            )
        admitted = self.evidence_ledger.add_candidates(
            turn_id=turn_id,
            candidates=result.candidates,
        )
        return ToolObservation(
            tool_call_id=call.tool_call_id,
            tool_name=call.name,
            status="partial" if result.diagnostics.is_degraded else "ok",
            payload={
                "evidence_ids": [item.evidence_id for item in admitted],
                "candidate_count": len(result.candidates),
                "admitted_count": len(admitted),
                "embedding_available": result.embedding_available,
                "diagnostics": result.diagnostics,
                "unavailable_channels": list(result.diagnostics.unavailable_channels),
            },
        )

    async def _spatial_operation(self, *, turn_id: str, call: ToolCall) -> ToolObservation:
        if self.spatial_service is None:
            return ToolObservation(
                tool_call_id=call.tool_call_id,
                tool_name=call.name,
                status="failed",
                payload={"error": "spatial service is unavailable"},
            )
        try:
            if call.name == "query_spatial_relation":
                left_operand = self._resolve_spatial_operand(call.arguments["left"])
                right_operand = self._resolve_spatial_operand(call.arguments["right"])
                result = await self.spatial_service.query_relation(
                    left=left_operand,
                    right=right_operand,
                    relation=str(call.arguments["relation"]),
                )
            elif call.name == "spatial_overlay":
                left_operand = self._resolve_spatial_operand(call.arguments["left"])
                right_operand = self._resolve_spatial_operand(call.arguments["right"])
                operation = str(call.arguments["operation"])
                result = await self.spatial_service.overlay(
                    left=left_operand,
                    right=right_operand,
                    operation=operation,
                )
                if isinstance(result, Mapping) and isinstance(result.get("geometry"), Mapping):
                    result = dict(result)
                    result["geometry_ref"] = self.geometry_store.put(
                        result["geometry"],
                        label=f"overlay:{operation}",
                    )
            else:
                distance_m = float(call.arguments["distance_m"])
                source_evidence_id = call.arguments.get("source_evidence_id")
                source_item = None
                if source_evidence_id is not None:
                    source_item = self.evidence_ledger.get(str(source_evidence_id))
                    if source_item is None:
                        return ToolObservation(
                            tool_call_id=call.tool_call_id,
                            tool_name=call.name,
                            status="failed",
                            payload={
                                "error": (
                                    f"source_evidence_id '{source_evidence_id}' "
                                    "does not exist in the current evidence ledger"
                                ),
                                "error_code": "INVALID_SOURCE_EVIDENCE_ID",
                            },
                        )
                    grounded, grounding_details = verify_distance_grounded_in_evidence(
                        distance_m=distance_m,
                        evidence_text=source_item.text,
                    )
                    if not grounded:
                        return ToolObservation(
                            tool_call_id=call.tool_call_id,
                            tool_name=call.name,
                            status="failed",
                            payload={
                                "error": (
                                    f"distance_m={distance_m} is not grounded in "
                                    f"source_evidence_id '{source_item.evidence_id}'"
                                ),
                                "error_code": "PARAMETER_NOT_GROUNDED_IN_EVIDENCE",
                                "source_evidence_id": source_item.evidence_id,
                                "distance_m": distance_m,
                                "grounding": grounding_details,
                            },
                        )

                if call.arguments.get("geometry_refs") is not None:
                    resolved_geoms = [
                        self._resolve_geometry_ref(str(ref))
                        for ref in call.arguments["geometry_refs"]
                    ]
                    buffer_output = await self.spatial_service.create_buffer(
                        geometries=resolved_geoms,
                        distance_m=distance_m,
                    )
                elif call.arguments.get("geometry_ref") is not None:
                    resolved_geom = self._resolve_geometry_ref(str(call.arguments["geometry_ref"]))
                    buffer_output = await self.spatial_service.create_buffer(
                        geometry=resolved_geom,
                        distance_m=distance_m,
                    )
                elif call.arguments.get("geometry") is not None:
                    buffer_output = await self.spatial_service.create_buffer(
                        geometry=call.arguments["geometry"],
                        distance_m=distance_m,
                    )
                else:
                    buffer_output = await self.spatial_service.create_buffer(
                        center=list(call.arguments["center"]),
                        distance=distance_m,
                    )

                if (
                    isinstance(buffer_output, Mapping)
                    and "geometry" in buffer_output
                    and "type" not in buffer_output
                ):
                    result = dict(buffer_output)
                    result.setdefault("operation", "buffer")
                    result.setdefault("distance_m", distance_m)
                else:
                    result = {
                        "operation": "buffer",
                        "geometry": buffer_output,
                        "distance_m": distance_m,
                    }

                if isinstance(result.get("geometry"), Mapping):
                    result["geometry_ref"] = self.geometry_store.put(
                        result["geometry"],
                        label="buffer",
                    )

                if source_item is not None:
                    result["source_evidence_id"] = source_item.evidence_id
                    result["parameter_grounding_verified"] = True
                    if source_item.citation_id:
                        result["source_citation_id"] = source_item.citation_id
        except _InvalidGeometryRefError as exc:
            return self._invalid_geometry_ref_observation(
                call=call,
                geometry_ref=exc.geometry_ref,
            )
        except Exception as exc:
            return ToolObservation(
                tool_call_id=call.tool_call_id,
                tool_name=call.name,
                status="failed",
                payload={"error": str(exc)},
            )
        evidence = self.evidence_ledger.add_observation(
            turn_id=turn_id,
            source="postgis",
            observation_key=call.tool_call_id,
            title=f"PostGIS {call.name}",
            payload=result,
        )
        return ToolObservation(
            tool_call_id=call.tool_call_id,
            tool_name=call.name,
            status="ok",
            payload={"result": result, "evidence_id": evidence.evidence_id},
        )

    async def _geosql_operation(self, *, turn_id: str, call: ToolCall) -> ToolObservation:
        try:
            plan = GeoQueryPlan.model_validate(dict(call.arguments))
            compiled = self.geosql_compiler.compile(plan)
            rows = await self.geosql_executor.execute(compiled)
        except Exception as exc:
            return ToolObservation(
                tool_call_id=call.tool_call_id,
                tool_name=call.name,
                status="failed",
                payload={"error": str(exc)},
            )

        geometries = []
        row_geom_refs: list[str] = []
        row_facts = []
        for raw_row in rows:
            row = dict(raw_row)
            geometry = row.pop("geometry", None)
            if isinstance(geometry, Mapping):
                geom_dict = dict(geometry)
                geometries.append(geom_dict)
                label_hint = row.get("feature_code") or row.get("adcode") or len(geometries)
                row_ref = self.geometry_store.put(
                    geom_dict,
                    label=f"{plan.target_table}:{label_hint}",
                )
                row["geometry_ref"] = row_ref
                row_geom_refs.append(row_ref)
            row_facts.append(row)

        result: dict[str, Any] = {
            "operation": plan.operation,
            "target_table": plan.target_table,
            "row_count": len(rows),
            "rows": row_facts,
        }
        if geometries:
            result["geojson"] = (
                geometries[0]
                if len(geometries) == 1
                else {"type": "GeometryCollection", "geometries": geometries}
            )
            result["geometry_refs"] = row_geom_refs
            result["geometry_ref"] = (
                row_geom_refs[0]
                if len(row_geom_refs) == 1
                else self.geometry_store.put(
                    result["geojson"],
                    label=f"{plan.target_table}:collection",
                )
            )

        evidence = self.evidence_ledger.add_observation(
            turn_id=turn_id,
            source="postgis",
            observation_key=call.tool_call_id,
            title=f"GeoSQL {plan.operation} on {plan.target_table}",
            payload=result,
        )
        return ToolObservation(
            tool_call_id=call.tool_call_id,
            tool_name=call.name,
            status="ok",
            payload={"result": result, "evidence_id": evidence.evidence_id},
        )

    def _reuse_evidence(self, *, turn_id: str, call: ToolCall) -> ToolObservation:
        query_text = str(call.arguments["query"]).strip()
        limit = int(call.arguments["limit"])
        matches = self.evidence_ledger.search_memory(
            query=query_text,
            exclude_turn_id=turn_id,
            limit=limit,
        )
        activated = self.evidence_ledger.activate_existing(
            turn_id=turn_id,
            evidence_ids=[item.evidence_id for item in matches],
        )
        return ToolObservation(
            tool_call_id=call.tool_call_id,
            tool_name=call.name,
            status="ok",
            payload={
                "evidence_ids": [item.evidence_id for item in activated],
                "match_count": len(activated),
            },
        )

    def _search_evidence_memory(self, *, turn_id: str, call: ToolCall) -> ToolObservation:
        query_text = str(call.arguments.get("query", "")).strip()
        limit = int(call.arguments.get("limit", 8))
        matches = self.evidence_ledger.search_memory(
            query=query_text,
            exclude_turn_id=None,
            limit=limit,
        )
        return ToolObservation(
            tool_call_id=call.tool_call_id,
            tool_name=call.name,
            status="ok",
            payload={
                "matches": [
                    {
                        "evidence_id": item.evidence_id,
                        "citation_id": item.citation_id,
                        "title": item.title,
                        "score": item.score,
                    }
                    for item in matches
                ],
                "evidence_ids": [item.evidence_id for item in matches],
                "matched_count": len(matches),
            },
        )


__all__ = [
    "RetrievalUnavailableError",
    "ResourceFuse",
    "ResourceFuseExceeded",
    "RetrievalRequestConstraints",
    "ToolCall",
    "ToolExecutionError",
    "ToolExecutionContext",
    "ToolObservation",
    "ToolRuntime",
    "build_default_tool_registry",
]
