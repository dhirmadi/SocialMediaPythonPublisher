"""PUB-058 part C: analyze, caption and sidecar exist once, in ``core/ai_stage.py``."""

from __future__ import annotations

from pathlib import Path

import pytest

import publisher_v2

SRC = Path(publisher_v2.__file__).parent


@pytest.mark.parametrize("caller", ["core/workflow.py", "web/service.py"])
@pytest.mark.parametrize(
    "step",
    [
        "analyzer.analyze",
        "create_multi_caption_pair_from_analysis",
        "create_caption_from_analysis",
        "fetch_recent_with_angles_by_platform",
        "sample_voice_examples",
        "save_drafts",
        "generate_and_upload_sidecar",
    ],
)
def test_callers_go_through_the_shared_step(caller: str, step: str) -> None:
    assert step not in (SRC / caller).read_text(encoding="utf-8")
    assert step in (SRC / "core/ai_stage.py").read_text(encoding="utf-8")
