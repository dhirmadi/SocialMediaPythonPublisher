"""PUB-129: the built-in default OpenAI models move off the retiring ids to ``gpt-6-luna``.

Each default is declared once (``config/schema.py``) and read by the env loader and the vision
benchmark. Only OpenAI is faked (``FakeOpenAI``); the benchmark script is loaded by path and its
``main()`` is never called, so no test makes a live request.

Names that do not exist before the implementation (``DEFAULT_VISION_MODEL``,
``DEFAULT_CAPTION_MODEL``, the script's ``_build_arg_parser``) are looked up inside the tests that
need them, so the pins in this file collect and pass on their own.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import re
from pathlib import Path
from typing import Any

import pydantic
import pytest
from caption_pipeline_fakes import MANAGED_STORAGE_ENV, FakeOpenAI, default_vision_payload, openai_config

from publisher_v2.config import loader as loader_module
from publisher_v2.config import schema as schema_module
from publisher_v2.config.loader import _load_openai_settings_from_env, load_application_config
from publisher_v2.config.orchestrator_models import OrchestratorAI
from publisher_v2.config.schema import OpenAIConfig
from publisher_v2.config.source import apply_orchestrator_ai_to_openai_cfg
from publisher_v2.core.models import CaptionSpec, ImageAnalysis
from publisher_v2.services.ai import (
    REASONING_TOKEN_HEADROOM,
    CaptionGeneratorOpenAI,
    VisionAnalyzerOpenAI,
    build_vision_request,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
LUNA = "gpt-6-luna"
MODEL_FIELDS = ("vision_model", "caption_model")
RETIRING = re.compile(r"gpt-4o|gpt-4\.1")
# The stale model-name prefix rule AC16 forbids; other "must start with" rules are fine.
MODEL_PREFIX_RULE = re.compile(
    r"model names? must (?:start|begin) with|must (?:start|begin) with.*gpt-4", re.IGNORECASE
)
CONFIGURATION_MD = REPO_ROOT / "docs_v2" / "05_Configuration" / "CONFIGURATION.md"
AI_PROMPTS_MD = REPO_ROOT / "docs_v2" / "07_AI" / "AI_PROMPTS_AND_MODELS.md"
OPENAI_PRICING_MD = REPO_ROOT / "docs_v2" / "07_AI" / "OPENAI_PRICING.md"
DOTENV_EXAMPLE = REPO_ROOT / "dotenv.v2.example"
README_MD = REPO_ROOT / "README.md"


def _field_default(field: str) -> Any:
    return OpenAIConfig.model_fields[field].default


@pytest.fixture
def env_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """A valid env-only configuration (copied from ``test_config_loader.valid_env_vars``)."""
    monkeypatch.setattr("publisher_v2.config.loader.load_dotenv", lambda *args, **kwargs: None)
    for key in (
        "EMAIL_SERVER",
        "CONTENT_SETTINGS",
        "CAPTIONFILE_SETTINGS",
        "CONFIRMATION_SETTINGS",
        "EMAIL_PASSWORD",
    ):
        monkeypatch.delenv(key, raising=False)
    for key, value in MANAGED_STORAGE_ENV.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test123")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:ABC")
    monkeypatch.setenv("STORAGE_PATHS", json.dumps({"root": "/Photos", "archive": "archive"}))
    monkeypatch.setenv("PUBLISHERS", json.dumps([{"type": "telegram", "channel_id": "@testchannel"}]))
    monkeypatch.setenv("OPENAI_SETTINGS", "{}")


# ---------- AC3 / AC4: one home for each default ----------


def test_schema_declares_one_default_per_model_setting() -> None:
    vision_default = getattr(schema_module, "DEFAULT_VISION_MODEL", None)
    caption_default = getattr(schema_module, "DEFAULT_CAPTION_MODEL", None)
    assert vision_default == LUNA, "schema.DEFAULT_VISION_MODEL must exist and be gpt-6-luna"
    assert caption_default == LUNA, "schema.DEFAULT_CAPTION_MODEL must exist and be gpt-6-luna"
    assert _field_default("vision_model") == vision_default
    assert _field_default("caption_model") == caption_default


def test_env_loader_source_names_no_model_id() -> None:
    source = Path(loader_module.__file__).read_text(encoding="utf-8")
    hits = [line.strip() for line in source.splitlines() if "gpt-" in line]
    assert hits == [], hits


# ---------- AC5 - AC7: env loader ----------


@pytest.mark.parametrize("settings", [{}, {"system_prompt": "x"}], ids=["empty", "system_prompt_only"])
def test_openai_settings_without_models_resolve_to_the_field_defaults(
    env_config: None, monkeypatch: pytest.MonkeyPatch, settings: dict[str, Any]
) -> None:
    monkeypatch.setenv("OPENAI_SETTINGS", json.dumps(settings))
    parsed = _load_openai_settings_from_env()
    assert parsed is not None
    config = load_application_config()
    for field in MODEL_FIELDS:
        assert parsed[field] == _field_default(field), field
        assert getattr(config.openai, field) == _field_default(field), field


@pytest.mark.parametrize(
    ("vision", "caption"),
    [("gpt-4o", "gpt-4o-mini"), ("gpt-4.1", "gpt-4.1-mini"), ("gpt-6-sol", "gpt-6.1-terra")],
)
def test_explicit_models_in_openai_settings_are_used_unchanged(
    env_config: None, monkeypatch: pytest.MonkeyPatch, vision: str, caption: str
) -> None:
    monkeypatch.setenv("OPENAI_SETTINGS", json.dumps({"vision_model": vision, "caption_model": caption}))
    config = load_application_config()
    assert config.openai.vision_model == vision
    assert config.openai.caption_model == caption


@pytest.mark.parametrize("value", [None, ""], ids=["null", "empty"])
@pytest.mark.parametrize("field", MODEL_FIELDS)
def test_null_or_empty_model_in_openai_settings_still_fails_validation(
    env_config: None, monkeypatch: pytest.MonkeyPatch, field: str, value: str | None
) -> None:
    monkeypatch.setenv("OPENAI_SETTINGS", json.dumps({field: value}))
    with pytest.raises(pydantic.ValidationError):
        load_application_config()


# ---------- AC8 / AC9: orchestrator payload ----------


def test_orchestrator_models_override_the_schema_defaults() -> None:
    ai = OrchestratorAI(credentials_ref="cred:openai", vision_model="vision-x", caption_model="caption-y")
    cfg = OpenAIConfig()
    apply_orchestrator_ai_to_openai_cfg(ai, cfg)
    assert cfg.vision_model == "vision-x"
    assert cfg.caption_model == "caption-y"


@pytest.mark.parametrize("omitted", MODEL_FIELDS)
def test_orchestrator_payload_missing_a_model_falls_back_to_gpt_6_luna(omitted: str) -> None:
    payload = {"vision_model": "vision-x", "caption_model": "caption-y"}
    payload.pop(omitted)
    ai = OrchestratorAI(credentials_ref="cred:openai", **payload)
    cfg = OpenAIConfig()
    apply_orchestrator_ai_to_openai_cfg(ai, cfg)
    assert getattr(cfg, omitted) == LUNA
    (kept,) = payload
    assert getattr(cfg, kept) == payload[kept]


# ---------- AC10 / AC11: request shape on the defaults ----------


async def test_default_analyzer_sends_the_reasoning_vision_request(fake_openai) -> None:
    fake = fake_openai(script=[default_vision_payload(1, {})])
    analyzer = VisionAnalyzerOpenAI(openai_config())
    await analyzer.analyze("http://tmp-url")
    assert len(fake.calls) == 1
    call = fake.calls[0]
    assert call.get("reasoning_effort") == "low"
    assert call.get("max_completion_tokens") == analyzer.max_completion_tokens + REASONING_TOKEN_HEADROOM
    assert "max_tokens" not in call
    assert "temperature" not in call


async def test_default_generator_sends_the_effort_none_multi_caption_request(fake_openai) -> None:
    specs = {
        "telegram": CaptionSpec(platform="telegram", style="conversational", hashtags="", max_length=4096),
        "email": CaptionSpec(platform="email", style="intimate", hashtags="", max_length=240),
    }
    fake = fake_openai(script=[json.dumps({"telegram": "Rope by the window.", "email": "Rope by the window."})])
    generator = CaptionGeneratorOpenAI(openai_config())
    analysis = ImageAnalysis(description="Rope across her shoulder by a window", mood="calm", tags=["rope"])
    await generator.generate_multi(analysis, specs)
    assert len(fake.calls) == 1
    call = fake.calls[0]
    assert call.get("reasoning_effort") == "none"
    assert "temperature" in call
    assert "max_completion_tokens" in call
    for key in ("max_tokens", "frequency_penalty", "presence_penalty"):
        assert key not in call, key


# ---------- AC12 / AC13: vision benchmark script ----------


def _benchmark_module(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Load ``scripts/vision_token_benchmark.py`` by path; never run its ``main()``.

    The script calls ``logging.basicConfig`` at import, so the root logger is restored afterwards.
    ``load_dotenv`` at import is the conftest's explicit-path-only rebind, so no ``.env`` is read.
    """
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", list(root.handlers))
    monkeypatch.setattr(root, "level", root.level)
    spec = importlib.util.spec_from_file_location(
        "vision_token_benchmark", REPO_ROOT / "scripts" / "vision_token_benchmark.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _clear_benchmark_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("OPENAI_API_KEY", "OPENAI_VISION_MODEL", "OPENAI_CAPTION_MODEL"):
        monkeypatch.delenv(key, raising=False)


def test_benchmark_model_arguments_default_to_the_schema_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_benchmark_env(monkeypatch)
    mod = _benchmark_module(monkeypatch)
    build_parser = getattr(mod, "_build_arg_parser", None)
    assert build_parser is not None, "scripts/vision_token_benchmark.py must expose _build_arg_parser()"
    args = build_parser().parse_args([])
    assert args.vision_model == _field_default("vision_model")
    assert args.caption_model == _field_default("caption_model")


def test_benchmark_builds_its_caption_spec_from_the_platform_styles(monkeypatch: pytest.MonkeyPatch) -> None:
    """PUB-058: the script read a style field that no longer exists and stopped before the first call."""
    spec = _benchmark_module(monkeypatch)._caption_spec_for_platform("telegram", "#x")
    assert (spec.platform, spec.max_length) == ("telegram", 4096)


def test_benchmark_model_environment_variables_override_the_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_benchmark_env(monkeypatch)
    mod = _benchmark_module(monkeypatch)
    build_parser = getattr(mod, "_build_arg_parser", None)
    assert build_parser is not None, "scripts/vision_token_benchmark.py must expose _build_arg_parser()"
    monkeypatch.setenv("OPENAI_VISION_MODEL", "vision-from-env")
    monkeypatch.setenv("OPENAI_CAPTION_MODEL", "caption-from-env")
    args = build_parser().parse_args([])
    assert args.vision_model == "vision-from-env"
    assert args.caption_model == "caption-from-env"


async def test_benchmark_vision_call_sends_the_built_vision_request_once(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_benchmark_env(monkeypatch)
    mod = _benchmark_module(monkeypatch)
    # The vision field default, and gpt-6-luna named outright so the request shape is
    # exercised on a reasoning model even before the default moves (a set: one entry after).
    for model in sorted({_field_default("vision_model"), LUNA}):
        fake = FakeOpenAI(script=[default_vision_payload(1, {})])
        await mod._call_openai(fake, model, "sys", "user", "data:image/jpeg;base64,AA", "low")
        assert len(fake.calls) == 1, model
        assert fake.calls[0] == build_vision_request(model, fake.calls[0]["messages"], mod.MAX_COMPLETION_TOKENS), model


async def test_benchmark_vision_call_does_not_retry_on_type_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_benchmark_env(monkeypatch)
    mod = _benchmark_module(monkeypatch)
    model = _field_default("vision_model")
    fake = FakeOpenAI(script=[TypeError("unexpected keyword argument"), default_vision_payload(1, {})])
    with pytest.raises(TypeError):
        await mod._call_openai(fake, model, "sys", "user", "data:image/jpeg;base64,AA", "low")
    assert len(fake.calls) == 1, f"expected one request, got {len(fake.calls)}"


# ---------- AC14: no retiring id left in code ----------


def test_only_the_price_table_and_the_pub_095_comment_name_a_retiring_model() -> None:
    hits: set[tuple[str, str]] = set()
    for base in (REPO_ROOT / "publisher_v2" / "src", REPO_ROOT / "scripts"):
        for path in base.rglob("*.py"):
            if "__pycache__" in path.parts:
                continue
            for line in path.read_text(encoding="utf-8").splitlines():
                if RETIRING.search(line):
                    hits.add((path.relative_to(REPO_ROOT).as_posix(), line.strip()))

    catalog = "publisher_v2/src/publisher_v2/tools/catalog.py"
    ai = "publisher_v2/src/publisher_v2/services/ai.py"
    price_rows = {(catalog, '"gpt-4o-mini": (0.15, 0.60),'), (catalog, '"gpt-4o": (2.50, 10.00),')}
    pub_095 = {
        h
        for h in hits
        if h[0] == ai and h[1].startswith("# PUB-095: reasoning models (gpt-6-luna replaces gpt-4o-mini")
    }
    assert len(pub_095) == 1, sorted(hits)
    assert hits == price_rows | pub_095, sorted(hits - price_rows - pub_095)


# ---------- AC15 - AC18, AC20: documentation ----------


def _lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines()


def _slice(lines: list[str], start: str, end: str) -> list[str]:
    """Lines from the first one starting with ``start`` up to (not including) the next starting with ``end``."""
    begin = next(i for i, line in enumerate(lines) if line.startswith(start))
    stop = next(i for i in range(begin + 1, len(lines)) if lines[i].startswith(end))
    return lines[begin:stop]


def _json_after_openai_settings(line: str) -> Any:
    """The JSON value of an ``OPENAI_SETTINGS=`` example line, or None when it is not one."""
    text = line.strip().lstrip("#").strip()
    marker = "OPENAI_SETTINGS="
    if marker in text:
        text = text.split(marker, 1)[1]
    text = re.sub(r"\s+-a\s+\S+\s*$", "", text).strip()
    if len(text) >= 2 and text[0] == text[-1] == "'":
        text = text[1:-1]
    try:
        return json.loads(text)
    except ValueError:
        return None


def test_configuration_doc_has_an_upgrade_note_for_the_new_defaults() -> None:
    section = _slice(_lines(CONFIGURATION_MD), "## 3.", "## 4.")
    text = "\n".join(section)
    assert LUNA in text
    assert "catalog" in text
    pins = [
        value
        for value in (_json_after_openai_settings(line) for line in section)
        if isinstance(value, dict) and "vision_model" in value and "caption_model" in value
    ]
    assert pins, "section 3 must show an OPENAI_SETTINGS pin example naming vision_model and caption_model"


def test_configuration_doc_names_no_retiring_model_outside_the_removed_ini_section() -> None:
    lines = _lines(CONFIGURATION_MD)
    removed = _slice(lines, "### 2.3", "## 3.")
    begin = lines.index(removed[0])
    remainder = lines[:begin] + lines[begin + len(removed) :]
    retiring = [line for line in remainder if RETIRING.search(line)]
    assert retiring == [], retiring
    # AC16 forbids only the model-name prefix rule, not the OPENAI_API_KEY ``sk-`` or folder path ``/`` rules.
    prefix_rule = [line for line in remainder if MODEL_PREFIX_RULE.search(line)]
    assert prefix_rule == [], prefix_rule


def test_configuration_doc_marks_openai_settings_required() -> None:
    lines = _lines(CONFIGURATION_MD)
    table = _slice(lines, "### 8.2", "### 8.3")
    (row,) = [line for line in table if re.match(r"^\| `OPENAI_SETTINGS` \|", line)]
    required = row.split("|")[3].strip()
    assert required.startswith("Yes"), row
    minimal = _slice(lines, "### 8.3", "### 8.4")
    assert any("OPENAI_SETTINGS=" in line for line in minimal), "section 8.3 must set OPENAI_SETTINGS"


def test_ai_pricing_and_env_example_docs_name_gpt_6_luna_as_the_default() -> None:
    sources = {
        "AI_PROMPTS_AND_MODELS.md section 1": _slice(_lines(AI_PROMPTS_MD), "## 1.", "## 2."),
        "OPENAI_PRICING.md section 1": _slice(_lines(OPENAI_PRICING_MD), "## 1.", "## 2."),
        "dotenv.v2.example": _lines(DOTENV_EXAMPLE),
    }
    for name, lines in sources.items():
        assert any(LUNA in line for line in lines), f"{name} must name {LUNA}"
        defaulting = [
            line
            for line in lines
            if RETIRING.search(line) and re.search(r"default|recommend", line, flags=re.IGNORECASE)
        ]
        assert defaulting == [], (name, defaulting)
    stale = [line for line in sources["dotenv.v2.example"] if re.search(r"gpt-4o|gpt-4\.1|gpt-3\.5|gpt-4-vision", line)]
    assert stale == [], stale


def test_no_openai_settings_example_holds_an_api_key() -> None:
    parsed = 0
    for path in (README_MD, DOTENV_EXAMPLE, CONFIGURATION_MD):
        for line in _lines(path):
            if "OPENAI_SETTINGS=" not in line:
                continue
            value = _json_after_openai_settings(line)
            if not isinstance(value, dict):
                continue
            parsed += 1
            assert "api_key" not in value, f"{path.name}: {line.strip()}"
    assert parsed >= 3, f"only {parsed} OPENAI_SETTINGS= examples parsed"
