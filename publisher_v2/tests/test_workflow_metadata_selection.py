from __future__ import annotations

import hashlib
from types import SimpleNamespace

import pytest
from caption_pipeline_fakes import FAKE_IMAGE_BYTES, make_app_config

from publisher_v2.core.models import ImageAnalysis, PublishResult
from publisher_v2.core.workflow import WorkflowOrchestrator
from publisher_v2.services.publishers.base import Publisher
from publisher_v2.services.storage_protocol import FileMetadata


class _MetadataStorage:
    def __init__(self) -> None:
        self.client = object()
        self.images_with_hashes: list[tuple[str, str]] = []
        self.download_map: dict[str, bytes] = {}
        self.temp_link = "https://temp"
        self.sidecar_raise = False
        self.archived = False

    async def list_images_with_hashes(self, folder: str):
        return list(self.images_with_hashes)

    async def list_images(self, folder: str):
        return [name for name, _ in self.images_with_hashes]

    async def download_image(self, folder: str, filename: str) -> bytes:
        return self.download_map[filename]

    async def get_temporary_link(self, folder: str, filename: str) -> str:
        return self.temp_link

    async def get_file_metadata(self, folder: str, filename: str) -> FileMetadata:
        return FileMetadata(file_id="file", revision="1", modified_at=None, size=None)

    async def write_sidecar_text(self, folder: str, filename: str, text: str) -> None:
        if self.sidecar_raise:
            raise RuntimeError("sidecar upload fail")

    async def archive_image(self, folder: str, filename: str, archive_folder: str) -> str:
        self.archived = True
        return filename


class _StubAnalyzer:
    async def analyze(self, link: str) -> tuple[ImageAnalysis, None]:
        return ImageAnalysis(
            description="desc",
            mood="calm",
            tags=["tag"],
            nsfw=False,
            safety_labels=[],
        ), None


class _StubAI:
    def __init__(self) -> None:
        self.analyzer = _StubAnalyzer()
        self.generator = SimpleNamespace(sd_caption_model="gpt-4o")

    async def create_multi_caption_pair_from_analysis(self, analysis, specs, **_kwargs):
        return dict.fromkeys(specs, "caption"), "sd caption", [], {}


class _SuccessPublisher(Publisher):
    @property
    def platform_name(self) -> str:
        return "stub"

    def is_enabled(self) -> bool:
        return True

    async def publish(self, image_path: str, caption: str, context: dict | None = None) -> PublishResult:
        return PublishResult(success=True, platform=self.platform_name)


def _make_orchestrator(storage: _MetadataStorage, publishers: list[Publisher] | None = None) -> WorkflowOrchestrator:
    cfg = make_app_config(content={"hashtag_string": "#tag", "archive": True}, captionfile={"artist_alias": "artist"})
    ai_service = _StubAI()  # type: ignore[arg-type]
    return WorkflowOrchestrator(cfg, storage, ai_service, publishers or [])  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_metadata_selection_no_images(monkeypatch: pytest.MonkeyPatch) -> None:
    storage = _MetadataStorage()
    storage.images_with_hashes = []

    orchestrator = _make_orchestrator(storage)
    result = await orchestrator.execute()
    assert result.success is False
    assert result.error == "No images found"


@pytest.mark.asyncio
async def test_metadata_selection_fast_path_duplicates(monkeypatch: pytest.MonkeyPatch) -> None:
    storage = _MetadataStorage()
    storage.images_with_hashes = [("one.jpg", "dbhash1")]
    storage.download_map["one.jpg"] = FAKE_IMAGE_BYTES

    monkeypatch.setattr("publisher_v2.core.workflow.load_posted", lambda: ({"h1"}, {"dbhash1"}))

    orchestrator = _make_orchestrator(storage)
    result = await orchestrator.execute()
    assert result.success is False
    assert "No new images to post" in (result.error or "")


@pytest.mark.asyncio
async def test_metadata_selection_specific_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    storage = _MetadataStorage()
    storage.images_with_hashes = [("one.jpg", "dbhash1")]
    storage.download_map["one.jpg"] = FAKE_IMAGE_BYTES

    orchestrator = _make_orchestrator(storage)
    result = await orchestrator.execute(select_filename="missing.jpg")
    assert result.success is False
    assert "Selected file not found" in (result.error or "")


async def test_selected_file_without_a_content_hash_is_used() -> None:
    """A listing entry without a hash gives an empty content hash, never None."""
    storage = _MetadataStorage()
    storage.images_with_hashes = [("one.jpg", None)]  # type: ignore[list-item]
    storage.download_map["one.jpg"] = FAKE_IMAGE_BYTES

    selection, _passed = await _make_orchestrator(storage)._select_image("one.jpg")

    assert (selection.error, selection.image_name, selection.content_hash) == (None, "one.jpg", "")


@pytest.mark.asyncio
async def test_metadata_sidecar_error_path(monkeypatch: pytest.MonkeyPatch) -> None:
    storage = _MetadataStorage()
    storage.images_with_hashes = [("one.jpg", "dbhash1")]
    storage.download_map["one.jpg"] = FAKE_IMAGE_BYTES
    storage.sidecar_raise = True

    saved: list[tuple[str, str]] = []
    monkeypatch.setattr("publisher_v2.core.workflow.save_posted", lambda *value: saved.append(value))

    def _raise_chmod(*_args, **_kwargs):
        raise PermissionError("chmod fail")

    def _raise_unlink(*_args, **_kwargs):
        raise OSError("unlink fail")

    monkeypatch.setattr("publisher_v2.core.workflow.os.chmod", _raise_chmod)
    monkeypatch.setattr("publisher_v2.core.workflow.os.unlink", _raise_unlink)

    orchestrator = _make_orchestrator(storage, [_SuccessPublisher()])
    result = await orchestrator.execute()

    assert result.success is True
    assert storage.archived is True
    assert saved == [(hashlib.sha256(FAKE_IMAGE_BYTES).hexdigest(), "dbhash1")]
