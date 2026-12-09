"""Adversarial & regression tests for hierarchical region normalization and create_buffer basis guardrails."""

from __future__ import annotations

from contextlib import asynccontextmanager
import re
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from app.services.agent.tools import CreateBufferInput
from app.services.spatial_service import RegionNotFoundError, SpatialService


class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return self

    def all(self):
        return list(self._rows)

    def one(self):
        return self._rows[0]


def _sql_like_match(text_val: str, pattern: str, escape_char: str = "\\") -> bool:
    """Accurate SQL LIKE matcher with ESCAPE support so wildcard bugs cannot hide in tests."""
    regex_parts = ["^"]
    i = 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == escape_char and i + 1 < len(pattern):
            regex_parts.append(re.escape(pattern[i + 1]))
            i += 2
            continue
        if ch == "%":
            regex_parts.append(".*")
        elif ch == "_":
            regex_parts.append(".")
        else:
            regex_parts.append(re.escape(ch))
        i += 1
    regex_parts.append("$")
    return re.match("".join(regex_parts), text_val) is not None


class _FakeSession:
    def __init__(self, regions: list[dict[str, str]], captured: list[dict] | None = None):
        self._regions = regions
        self._captured = captured

    async def execute(self, sql, params):
        sql_text = str(sql)
        if self._captured is not None:
            self._captured.append({"sql": sql_text, "params": dict(params)})
        if "ST_Buffer" in sql_text:
            return _FakeResult(
                [
                    {
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [[[104.0, 30.5], [104.01, 30.5], [104.01, 30.51], [104.0, 30.5]]],
                        },
                        "area_m2": 12345.67,
                        "bbox": [104.0, 30.5, 104.01, 30.51],
                    }
                ]
            )
        if "WHERE adcode = :adcode" in sql_text:
            return _FakeResult([r for r in self._regions if r["adcode"] == params["adcode"]])
        if "WHERE region_name = :region_name" in sql_text:
            return _FakeResult([r for r in self._regions if r["region_name"] == params["region_name"]])
        if "WHERE region_name LIKE :prefix" in sql_text:
            return _FakeResult(
                [r for r in self._regions if _sql_like_match(r["region_name"], params["prefix"])]
            )
        return _FakeResult([])


def _fake_pg_cm(session):
    @asynccontextmanager
    async def _cm():
        yield session

    return _cm


@pytest.mark.asyncio
async def test_resolve_region_handles_composite_and_special_names():
    regions = [
        {"adcode": "510000", "region_name": "四川省"},
        {"adcode": "510100", "region_name": "成都市"},
        {"adcode": "510116", "region_name": "双流区"},
        {"adcode": "320000", "region_name": "江苏省"},
        {"adcode": "320600", "region_name": "南通市"},
        {"adcode": "320612", "region_name": "通州区"},
        {"adcode": "110000", "region_name": "北京市"},
        {"adcode": "110112", "region_name": "通州区"},
        {"adcode": "520000", "region_name": "贵州省"},
        {"adcode": "522323", "region_name": "普安县"},
        {"adcode": "440000", "region_name": "广东省"},
        {"adcode": "440100", "region_name": "广州市"},
        {"adcode": "440106", "region_name": "天河区"},
        {"adcode": "420000", "region_name": "湖北省"},
        {"adcode": "421000", "region_name": "荆州市"},
        {"adcode": "421002", "region_name": "沙市区"},
    ]
    service = SpatialService()
    with patch("app.services.spatial_service.db_manager.get_postgres_session", _fake_pg_cm(_FakeSession(regions))):
        assert await service.resolve_region(region_name="成都市双流区") == {"adcode": "510116", "region_name": "双流区"}
        assert await service.resolve_region(region_name=" 四川省成都市双流区 ") == {"adcode": "510116", "region_name": "双流区"}
        # Names containing 州/市/区 must NOT be truncated or silently resolve to parent city
        assert await service.resolve_region(region_name="江苏省南通市通州区") == {"adcode": "320612", "region_name": "通州区"}
        assert await service.resolve_region(region_name="北京市通州区") == {"adcode": "110112", "region_name": "通州区"}
        assert await service.resolve_region(region_name="贵州省普安县") == {"adcode": "522323", "region_name": "普安县"}
        assert await service.resolve_region(region_name="广东省广州市天河区") == {"adcode": "440106", "region_name": "天河区"}
        assert await service.resolve_region(region_name="湖北省荆州市沙市区") == {"adcode": "421002", "region_name": "沙市区"}


@pytest.mark.asyncio
async def test_resolve_region_rejects_mismatched_parent_and_like_wildcards():
    regions = [
        {"adcode": "510000", "region_name": "四川省"},
        {"adcode": "510100", "region_name": "成都市"},
        {"adcode": "510116", "region_name": "双流区"},
        {"adcode": "440000", "region_name": "广东省"},
        {"adcode": "130000", "region_name": "河北省"},
        {"adcode": "130100", "region_name": "石家庄市"},
        {"adcode": "130102", "region_name": "长安区"},
        {"adcode": "610000", "region_name": "陕西省"},
        {"adcode": "610100", "region_name": "西安市"},
        {"adcode": "610116", "region_name": "长安区"},
    ]
    service = SpatialService()
    with patch("app.services.spatial_service.db_manager.get_postgres_session", _fake_pg_cm(_FakeSession(regions))):
        assert await service.resolve_region(region_name="陕西省西安市长安区") == {"adcode": "610116", "region_name": "长安区"}
        assert await service.resolve_region(region_name="石家庄市长安区") == {"adcode": "130102", "region_name": "长安区"}

        # Adversarial cross-province / fake parent / trailing garbage / LIKE wildcards
        for bad_name in (
            "广东省双流区",
            "不存在省双流区",
            "四川省西安市长安区",
            "成都市双流区不存在镇",
            "%",
            "%双流%",
            "四_省",
        ):
            with pytest.raises(RegionNotFoundError):
                await service.resolve_region(region_name=bad_name)


def test_create_buffer_input_rejects_inf_nan_center_and_basis_conflicts():
    valid = CreateBufferInput(
        geometry_ref="g_1",
        distance_m=30.0,
        half_width_m=13.5,
        boundary_basis="centerline_with_half_width",
        source_evidence_id="ev_1",
    )
    assert valid.half_width_m == 13.5

    with pytest.raises(ValidationError):
        CreateBufferInput(geometry_ref="g_1", distance_m=float("inf"))
    with pytest.raises(ValidationError):
        CreateBufferInput(geometry_ref="g_1", distance_m=30.0, half_width_m=150.0)
    with pytest.raises(ValidationError):
        CreateBufferInput(center=(104.0, 30.5), distance_m=30.0, half_width_m=10.0)
    with pytest.raises(ValidationError):
        CreateBufferInput(
            geometry_ref="g_1",
            distance_m=30.0,
            half_width_m=10.0,
            boundary_basis="right_of_way_edge",
        )


@pytest.mark.asyncio
async def test_create_buffer_validates_line_geometry_and_finite_half_width():
    captured: list[dict] = []
    service = SpatialService()
    line = {"type": "LineString", "coordinates": [[103.99, 30.53], [104.01, 30.54]]}
    polygon = {
        "type": "Polygon",
        "coordinates": [[[104.0, 30.5], [104.01, 30.5], [104.01, 30.51], [104.0, 30.5]]],
    }
    with patch("app.services.spatial_service.db_manager.get_postgres_session", _fake_pg_cm(_FakeSession([], captured))):
        out = await service.create_buffer(geometry=line, distance_m=30.0, half_width_m=15.0)
        assert out["distance_m"] == 30.0
        assert out["half_width_m"] == 15.0
        assert out["effective_distance_m"] == 45.0
        assert out["boundary_basis"] == "centerline_with_half_width"
        assert captured[0]["params"]["distance"] == 45.0

        with pytest.raises(ValueError, match="LineString"):
            await service.create_buffer(geometry=polygon, distance_m=30.0, half_width_m=10.0)
        with pytest.raises(ValueError, match="finite"):
            await service.create_buffer(geometry=line, distance_m=30.0, half_width_m=float("nan"))
