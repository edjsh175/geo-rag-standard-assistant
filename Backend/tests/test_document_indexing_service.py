from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from app.services.document_indexing_service import DocumentIndexingService
from app.services.document_chunker import DocumentChunk
from app.services.document_parser import ParsedDocument
from app.services.document_text_extractor import UnsupportedDocumentParser


@dataclass
class FakeStorage:
    local_path: Path

    async def download_version_to_temp(self, payload: dict[str, Any]) -> Path:
        assert payload["storage_key"] == "uploads/doc-1/planning.md"
        return self.local_path


class FakeParser:
    def parse(self, path: Path, content_type: str):
        assert path.name == "planning.md"
        assert content_type == "text/markdown"
        return ParsedDocument(
            markdown="# 第一章\n\n规划文本需要进入检索。",
            metadata={"parser": "fake"},
        )


class FakeUnsupportedParser:
    def parse(self, path: Path, content_type: str):
        raise UnsupportedDocumentParser("Legacy .doc parsing is not supported.")


class FakeChunker:
    def chunk(self, document: ParsedDocument) -> list[DocumentChunk]:
        assert document.metadata["parser"] == "fake"
        return [
            DocumentChunk(
                content=document.markdown,
                header_path="第一章",
                page_number=None,
            )
        ]


class FakeEmbeddings:
    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        assert texts
        return [[0.1, 0.2, 0.3] for _ in texts]


class FakeRepository:
    def __init__(self) -> None:
        self.stages: list[str] = []
        self.chunks: list[dict[str, Any]] = []
        self.failures: list[dict[str, Any]] = []
        self.succeeded = False

    async def get_indexing_payload(self, job_id: str) -> dict[str, Any]:
        assert job_id == "job-1"
        return {
            "job_id": "job-1",
            "document_id": "doc-1",
            "version_id": "version-1",
            "title": "规划文本",
            "filename": "planning.md",
            "file_type": "md",
            "mime_type": "text/markdown",
            "storage_key": "uploads/doc-1/planning.md",
            "metadata": {"title": "规划文本"},
            "spatial_metadata": None,
            "deleted_at": None,
        }

    async def mark_job_running(self, job_id: str, stage: str) -> None:
        self.stages.append(stage)

    async def update_job_stage(self, job_id: str, stage: str) -> None:
        self.stages.append(stage)

    async def replace_chunks(self, **payload: Any) -> None:
        self.chunks = payload["chunks"]

    async def mark_job_succeeded(self, job_id: str) -> None:
        self.succeeded = True

    async def mark_job_failed(self, job_id: str, error: str, retrying: bool = False) -> None:
        self.failures.append({"job_id": job_id, "error": error, "retrying": retrying})


@pytest.mark.asyncio
async def test_indexing_service_extracts_chunks_embeds_and_marks_success(tmp_path) -> None:
    local_path = tmp_path / "planning.md"
    local_path.write_text("# 第一章\n\n规划文本需要进入检索。", encoding="utf-8")
    repository = FakeRepository()
    service = DocumentIndexingService(
        repository=repository,
        storage=FakeStorage(local_path),
        parser=FakeParser(),
        chunker=FakeChunker(),
        embedding_provider=FakeEmbeddings(),
    )

    await service.run_job("job-1")

    assert repository.stages == ["parsing", "chunking", "embedding"]
    assert repository.succeeded is True
    assert repository.chunks
    assert repository.chunks[0]["content"] == "# 第一章\n\n规划文本需要进入检索。"
    assert repository.chunks[0]["header_path"] == "第一章"
    assert repository.chunks[0]["metadata"]["title"] == "规划文本"
    assert repository.chunks[0]["metadata"]["parser"] == "fake"
    assert repository.chunks[0]["embedding"] == [0.1, 0.2, 0.3]


@pytest.mark.asyncio
async def test_indexing_service_does_not_retry_unsupported_parser(tmp_path) -> None:
    local_path = tmp_path / "planning.doc"
    local_path.write_bytes(b"legacy doc")
    repository = FakeRepository()
    service = DocumentIndexingService(
        repository=repository,
        storage=FakeStorage(local_path),
        parser=FakeUnsupportedParser(),
        chunker=FakeChunker(),
        embedding_provider=FakeEmbeddings(),
    )

    with pytest.raises(UnsupportedDocumentParser):
        await service.run_job("job-1", retrying_on_error=True)

    assert repository.failures == [
        {
            "job_id": "job-1",
            "error": "Legacy .doc parsing is not supported.",
            "retrying": False,
        }
    ]


@pytest.mark.asyncio
async def test_indexing_service_strips_nul_bytes_and_offloads_sync_io(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    from app.services import document_indexing_service as idx_mod

    local_path = tmp_path / "dirty.pdf"
    local_path.write_bytes(b"fake pdf")

    thread_calls: list[str] = []
    real_to_thread = asyncio.to_thread

    async def spy_to_thread(func, *args, **kwargs):
        thread_calls.append(getattr(func, "__name__", str(func)))
        return await real_to_thread(func, *args, **kwargs)

    monkeypatch.setattr(idx_mod.asyncio, "to_thread", spy_to_thread)

    class NulParser:
        def parse(self, path: Path, content_type: str):
            return ParsedDocument(
                markdown="# 第一章\x00\n\n含空字节\x00的正文。",
                metadata={"parser": "fake", "note": "meta\x00value"},
            )

    class NulChunker:
        def chunk(self, document: ParsedDocument) -> list[DocumentChunk]:
            assert "\x00" not in document.markdown
            assert "\x00" not in document.metadata["note"]
            return [
                DocumentChunk(
                    content=document.markdown + "\x00",
                    header_path="第一章\x00",
                    page_number=1,
                )
            ]

    class SpyEmbeddings:
        def __init__(self) -> None:
            self.inputs: list[str] = []

        async def embed_texts(self, texts: list[str]) -> list[list[float]]:
            self.inputs.extend(texts)
            return [[0.2, 0.4, 0.6] for _ in texts]

    # Verify MinioDocumentVersionStorage offloads fget_object via asyncio.to_thread
    storage = idx_mod.MinioDocumentVersionStorage.__new__(idx_mod.MinioDocumentVersionStorage)

    class _FakeMinioClient:
        def fget_object(self, bucket: str, key: str, dest: str) -> None:
            Path(dest).write_bytes(b"downloaded")

    storage.client = _FakeMinioClient()
    downloaded = await storage.download_version_to_temp(
        {"storage_bucket": "b", "storage_key": "uploads/doc-1/dirty.pdf", "filename": "dirty.pdf"}
    )
    assert downloaded.exists()
    downloaded.unlink(missing_ok=True)
    assert "fget_object" in thread_calls

    repository = FakeRepository()
    emb = SpyEmbeddings()
    service = DocumentIndexingService(
        repository=repository,
        storage=FakeStorage(local_path),
        parser=NulParser(),
        chunker=NulChunker(),
        embedding_provider=emb,
    )

    # Align FakeStorage assertion key
    local_planning = tmp_path / "planning.md"
    local_planning.write_text("x", encoding="utf-8")
    service.storage = FakeStorage(local_planning)

    await service.run_job("job-1")

    assert "parse" in thread_calls
    assert repository.succeeded is True
    assert all("\x00" not in text for text in emb.inputs)
    chunk = repository.chunks[0]
    assert "\x00" not in chunk["content"]
    assert "\x00" not in (chunk["header_path"] or "")
    assert "\x00" not in chunk["metadata"]["note"]
    assert chunk["content"] == "# 第一章\n\n含空字节的正文。"
    assert chunk["header_path"] == "第一章"
