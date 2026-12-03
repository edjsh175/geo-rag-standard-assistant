"""Tests for SpatialService.overlay precision/payload limit and Celery in-process fallback."""

from __future__ import annotations

import asyncio
import json
import threading
from typing import Any

import pytest

from app.core.database import db_manager
from app.services.document_lifecycle_service import CeleryDocumentIndexDispatcher
from app.services.spatial_service import MAX_OVERLAY_GEOMETRY_BYTES, SpatialService
from app.worker import document_tasks


def _make_polygon(num_points: int) -> dict[str, Any]:
    ring = [[104.0 + (i * 0.00001), 30.0 + (i * 0.00001)] for i in range(num_points)]
    ring.append(ring[0])
    return {"type": "Polygon", "coordinates": [ring]}


def _mock_overlay_session(
    monkeypatch: pytest.MonkeyPatch,
    *,
    n_points: int,
    geometry: dict[str, Any] | None,
    captured_sql: list[str] | None = None,
    area_m2: float = 12345.6,
    bbox: list[float] | None = None,
) -> None:
    resolved_bbox = bbox or [104.0, 30.0, 104.2, 30.2]

    class _MockResult:
        def mappings(self) -> "_MockResult":
            return self

        def one(self) -> dict[str, Any]:
            return {
                "left_found": True,
                "right_found": True,
                "left_area_m2": 50000.0,
                "right_area_m2": 40000.0,
                "geom_type": "ST_Polygon",
                "n_points": n_points,
                "area_m2": area_m2,
                "bbox": resolved_bbox,
                "geometry": geometry,
            }

    class _MockSession:
        async def execute(self, sql: Any, params: dict[str, Any]) -> _MockResult:
            if captured_sql is not None:
                captured_sql.append(str(sql))
            return _MockResult()

    class _MockContext:
        async def __aenter__(self) -> _MockSession:
            return _MockSession()

        async def __aexit__(self, *args: Any) -> None:
            return None

    monkeypatch.setattr(db_manager, "get_postgres_session", lambda: _MockContext())


@pytest.mark.asyncio
async def test_overlay_sql_uses_0_00001_tolerance_and_500_point_threshold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured_sql: list[str] = []
    pt = {"type": "Point", "coordinates": [104.0, 30.0]}
    poly = _make_polygon(10)

    _mock_overlay_session(
        monkeypatch,
        n_points=500,
        geometry=poly,
        captured_sql=captured_sql,
    )
    service = SpatialService()
    res_500 = await service.overlay(
        left={"geometry": pt},
        right={"geometry": pt},
        operation="intersection",
    )

    assert len(captured_sql) == 1
    sql_text = captured_sql[0]
    assert "ST_NPoints(result_geom) > 500" in sql_text
    assert "ST_SimplifyPreserveTopology(result_geom, 0.00001)" in sql_text
    assert "ST_NPoints(result_geom) > 100" not in sql_text
    assert "ST_SimplifyPreserveTopology(result_geom, 0.001)" not in sql_text
    assert res_500["point_count"] == 500
    assert res_500["is_simplified"] is False

    _mock_overlay_session(
        monkeypatch,
        n_points=501,
        geometry=poly,
        captured_sql=captured_sql,
    )
    res_501 = await service.overlay(
        left={"geometry": pt},
        right={"geometry": pt},
        operation="intersection",
    )
    assert res_501["point_count"] == 501
    assert res_501["is_simplified"] is True


@pytest.mark.asyncio
async def test_overlay_preserves_geometry_between_16kb_and_256kb_and_truncates_above_256kb(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert MAX_OVERLAY_GEOMETRY_BYTES == 262144
    pt = {"type": "Point", "coordinates": [104.0, 30.0]}
    service = SpatialService()

    # ~50 KB geometry (> 16 KB and <= 256 KB) must be preserved intact
    medium_poly = _make_polygon(1500)
    medium_bytes = len(json.dumps(medium_poly, ensure_ascii=False).encode("utf-8"))
    assert 16384 < medium_bytes <= 262144

    _mock_overlay_session(
        monkeypatch,
        n_points=1501,
        geometry=medium_poly,
        area_m2=24680.5,
        bbox=[104.0, 30.0, 104.02, 30.02],
    )
    medium_res = await service.overlay(
        left={"geometry": pt},
        right={"geometry": pt},
        operation="intersection",
    )
    assert medium_res["geometry_truncated"] is False
    assert medium_res["geometry"] == medium_poly
    assert "geometry_truncation_notice" not in medium_res
    assert medium_res["area_m2"] == 24680.5
    assert medium_res["bbox"] == [104.0, 30.0, 104.02, 30.02]

    # > 256 KB geometry must be truncated while preserving area_m2 and bbox
    oversized_poly = _make_polygon(13000)
    oversized_bytes = len(json.dumps(oversized_poly, ensure_ascii=False).encode("utf-8"))
    assert oversized_bytes > 262144

    _mock_overlay_session(
        monkeypatch,
        n_points=13001,
        geometry=oversized_poly,
        area_m2=98765.4,
        bbox=[104.0, 30.0, 104.1, 30.1],
    )
    oversized_res = await service.overlay(
        left={"geometry": pt},
        right={"geometry": pt},
        operation="difference",
    )
    assert oversized_res["geometry"] is None
    assert oversized_res["geometry_truncated"] is True
    assert "262144" in oversized_res["geometry_truncation_notice"]
    assert oversized_res["area_m2"] == 98765.4
    assert oversized_res["bbox"] == [104.0, 30.0, 104.1, 30.1]


@pytest.mark.asyncio
async def test_celery_dispatcher_schedules_inprocess_runner_on_delay_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _broken_delay(job_id: str) -> None:
        raise ConnectionError("redis unavailable")

    monkeypatch.setattr(document_tasks.index_document_job, "delay", _broken_delay)

    ran_jobs: list[str] = []
    done_event = asyncio.Event()

    async def _runner(job_id: str) -> None:
        ran_jobs.append(job_id)
        done_event.set()

    dispatcher = CeleryDocumentIndexDispatcher(
        enable_inprocess_fallback=True,
        inprocess_runner=_runner,
    )
    dispatcher.dispatch_index_job("job-fallback-1")

    assert len(dispatcher._background_tasks) == 1
    await asyncio.wait_for(done_event.wait(), timeout=2.0)
    await asyncio.sleep(0)

    assert ran_jobs == ["job-fallback-1"]
    assert len(dispatcher._background_tasks) == 0


@pytest.mark.asyncio
async def test_celery_dispatcher_swallows_inprocess_runner_errors(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def _broken_delay(job_id: str) -> None:
        raise RuntimeError("broker down")

    monkeypatch.setattr(document_tasks.index_document_job, "delay", _broken_delay)

    done_event = asyncio.Event()

    async def _failing_runner(job_id: str) -> None:
        try:
            raise ValueError(f"indexing boom for {job_id}")
        finally:
            done_event.set()

    dispatcher = CeleryDocumentIndexDispatcher(
        enable_inprocess_fallback=True,
        inprocess_runner=_failing_runner,
    )
    dispatcher.dispatch_index_job("job-error-1")

    await asyncio.wait_for(done_event.wait(), timeout=2.0)
    await asyncio.gather(*list(dispatcher._background_tasks))

    assert "In-process document index fallback failed for job-error-1" in caplog.text


@pytest.mark.asyncio
async def test_celery_dispatcher_skips_inprocess_fallback_when_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _broken_delay(job_id: str) -> None:
        raise ConnectionError("redis unavailable")

    monkeypatch.setattr(document_tasks.index_document_job, "delay", _broken_delay)

    ran_jobs: list[str] = []

    async def _runner(job_id: str) -> None:
        ran_jobs.append(job_id)

    dispatcher = CeleryDocumentIndexDispatcher(
        enable_inprocess_fallback=False,
        inprocess_runner=_runner,
    )
    dispatcher.dispatch_index_job("job-disabled-1")
    await asyncio.sleep(0.05)

    assert ran_jobs == []
    assert len(dispatcher._background_tasks) == 0


def test_celery_dispatcher_uses_daemon_thread_without_running_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _broken_delay(job_id: str) -> None:
        raise ConnectionError("redis unavailable")

    monkeypatch.setattr(document_tasks.index_document_job, "delay", _broken_delay)

    ran_jobs: list[str] = []
    done_event = threading.Event()

    async def _runner(job_id: str) -> None:
        ran_jobs.append(job_id)
        done_event.set()

    dispatcher = CeleryDocumentIndexDispatcher(
        enable_inprocess_fallback=True,
        inprocess_runner=_runner,
    )
    dispatcher.dispatch_index_job("job-sync-1")

    assert done_event.wait(timeout=2.0)
    assert ran_jobs == ["job-sync-1"]
