"""Unit tests verifying the four canonical capability domains in ToolRegistry."""

from __future__ import annotations

from app.services.agent.tool_policy import DEFAULT_TOOL_RISK_MAP
from app.services.agent.tools import (
    TOOL_DOMAIN_MAP,
    CapabilityDomain,
    ToolSpec,
    build_default_tool_registry,
)
from pydantic import BaseModel


class _DummyArgs(BaseModel):
    value: str = "ok"


def test_default_registry_covers_all_four_capability_domains() -> None:
    registry = build_default_tool_registry()
    specs = registry.specs()
    assert len(specs) == 17
    assert all(spec.domain is not None for spec in specs)

    domain_sets = {
        domain: {spec.name for spec in registry.specs_by_domain(domain)}
        for domain in CapabilityDomain
    }
    assert domain_sets[CapabilityDomain.KNOWLEDGE_RETRIEVAL] == {
        "retrieve_kb",
        "list_applicable_standards",
        "search_evidence_memory",
        "reuse_evidence",
    }
    assert domain_sets[CapabilityDomain.SPATIAL_DATA] == {
        "import_vector_dataset",
        "query_geospatial_data",
        "inspect_layer_features",
        "get_feature_geometry",
    }
    assert domain_sets[CapabilityDomain.SPATIAL_COMPLIANCE] == {
        "query_spatial_relation",
        "create_buffer",
        "spatial_overlay",
    }
    assert domain_sets[CapabilityDomain.WEBGIS_VISUALIZATION] == {
        "select_region",
        "render_geojson_layer",
        "set_layer_visibility",
        "set_vector_style",
        "fit_vector_layer",
        "locate_map",
    }

    union_names = set().union(*domain_sets.values())
    assert union_names == registry.names()
    assert sum(len(group) for group in domain_sets.values()) == len(specs)
    assert dict(TOOL_DOMAIN_MAP) == {spec.name: spec.domain for spec in specs}


def test_default_tool_risk_map_covers_all_registered_tools() -> None:
    registry = build_default_tool_registry()
    assert registry.names().issubset(set(DEFAULT_TOOL_RISK_MAP))


def test_tool_spec_domain_defaults_to_none_for_backward_compatibility() -> None:
    spec = ToolSpec(name="custom", description="compat", input_model=_DummyArgs)
    assert spec.domain is None
