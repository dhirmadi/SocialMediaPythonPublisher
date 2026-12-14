# PUB-130 Email Image Size Cap Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Email gets a variant capped at 2048 px wide, instead of the untouched original.

**Architecture:** The orchestrator already renders one variant per publisher in `WorkflowOrchestrator._render_publish_variants` (#83), reading `resize_width_px` per platform from static config. Giving `email` a width in the YAML and the `PlatformLimitsConfig` default is the whole behavior change. Everything else is tests that pin the edges, plus rewording that is now wrong.

**Tech Stack:** Python 3.12, Pillow, Pydantic v2 static config, pytest (asyncio auto, random order).

**Spec:** `docs_v2/roadmap/PUB-130_email-image-size-cap.md` · **Handoff (exact test names):** `docs_v2/roadmap/PUB-130_handoff.md`

## Global Constraints

- Email width: `resize_width_px: 2048`. Telegram stays `1280`.
- Width is measured after EXIF orientation (`ImageOps.exif_transpose`), as `ensure_max_width` already does.
- The source format is kept: JPEG in, JPEG out; PNG in, PNG out.
- An image whose width is ≤ 2048 reaches email byte-identical to the source.
- Preview, dry-publish and debug never render variants.
- Test function names exactly as in the handoff table. Append to existing test files; never `Write` over them.
- Gates: `uv run ruff format --check .`, `uv run ruff check .`, `uv run mypy publisher_v2/src --ignore-missing-imports`, `uv run pytest`. Coverage ≥80% on affected modules, ≥85% overall.

## Review Focus

1. A CMYK JPEG wider than 2048 (print exports): email gets a decodable JPEG 2048 wide, with no save error and no fallback. Test: `test_email_variant_handles_cmyk_jpeg` (Task 2).
2. An RGBA PNG wider than 2048: email gets a PNG 2048 wide that still has its alpha (mode `RGBA`). Test: `test_email_variant_keeps_png_alpha` (Task 2).
3. Raw 3000×2000 with EXIF Orientation 6, so 2000 wide once oriented: no resize, bytes identical, EXIF kept so the recipient still rotates it. Test: `test_email_variant_rotated_under_width_is_copied` (Task 2).
4. A portrait 4000×6000 with no EXIF: email gets 2048×3072. A tall image is capped by width only, as the spec's Risks accept. Covered by the same arithmetic as AC2; no extra test.
5. Variant temp files must still be deleted after the run, including the resized email file. Covered by the existing `test_source_temp_file_unchanged_and_variants_cleaned_up`, which now gets a variant path for email; no new test.

---

### Task 1: Email width in static config

**Files:**
- Modify: `publisher_v2/src/publisher_v2/config/static/platform_limits.yaml`
- Modify: `publisher_v2/src/publisher_v2/config/static_loader.py` (`PlatformLimitsConfig.email`)
- Test: `publisher_v2/tests/test_static_config_loader.py`, `publisher_v2/tests/test_publish_variants.py`

**Interfaces:**
- Consumes: `get_static_config()`, `load_static_config(None)` with `PV2_STATIC_CONFIG_DIR`; `_RecordingPublisher`, `BaseDummyStorage`, `make_app_config`, `stub_ai_service` (already in `test_publish_variants.py`).
- Produces: test helper `_jpeg_bytes(width: int, height: int, *, orientation: int | None = None, mode: str = "RGB", quality: int = 95) -> bytes` in `test_publish_variants.py`. When `orientation` is set, it writes EXIF tag `0x0112`. Task 2 uses it. It also produces `async def _run_publish(source: bytes, filename: str) -> dict[str, dict[str, Any]]`, which runs `execute()` with telegram and email recording publishers, asserts success, and returns `received`.

- [ ] **Step 1: Write the failing tests**

In `test_static_config_loader.py`:
```python
def test_email_resize_width_yaml_and_default_agree(tmp_path: Path, monkeypatch) -> None:
    assert get_static_config().platform_limits.email.resize_width_px == 2048
    monkeypatch.setenv("PV2_STATIC_CONFIG_DIR", str(tmp_path))
    assert load_static_config(None).platform_limits.email.resize_width_px == 2048
```
In `test_publish_variants.py`, add `_jpeg_bytes`, `_run_publish`, and:
```python
async def test_email_variant_capped_to_2048_wide_jpeg() -> None:
    received = await _run_publish(_jpeg_bytes(3000, 2000), "test.jpg")
    with Image.open(BytesIO(received["email"]["bytes"])) as img:
        assert img.format == "JPEG"
        assert img.size == (2048, 1365)
```

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest publisher_v2/tests/test_static_config_loader.py::test_email_resize_width_yaml_and_default_agree publisher_v2/tests/test_publish_variants.py::test_email_variant_capped_to_2048_wide_jpeg -p no:randomly -v`
Expected: both FAIL. The first gets `None == 2048`. The second gets size `(3000, 2000)`.

- [ ] **Step 3: Set the width**

Add `resize_width_px: 2048` under `email:` in `platform_limits.yaml`, and `resize_width_px=2048` in the `PlatformLimitsConfig.email` default. No other code changes.

- [ ] **Step 4: Run them to verify they pass, plus the whole variants file**

Run: `uv run pytest publisher_v2/tests/test_static_config_loader.py publisher_v2/tests/test_publish_variants.py -v`
Expected: all PASS, including the two existing #83 tests (their 2000-wide source is under 2048).

- [ ] **Step 5: Commit**

```bash
git add publisher_v2/src/publisher_v2/config/static/platform_limits.yaml publisher_v2/src/publisher_v2/config/static_loader.py publisher_v2/tests/test_static_config_loader.py publisher_v2/tests/test_publish_variants.py
git commit -m "Cap emailed images at 2048 px wide (PUB-130)"
```

### Task 2: Pin the edges and fix the stale wording

**Files:**
- Modify: `publisher_v2/src/publisher_v2/core/workflow.py` (`_render_publish_variants` docstring only)
- Test: `publisher_v2/tests/test_publish_variants.py`

**Interfaces:**
- Consumes: `_jpeg_bytes`, `_run_publish` from Task 1; `_png_bytes(width, height)` (existing; add a `mode: str = "RGB"` keyword for the RGBA case).
- Produces: nothing later tasks use.

These tests pin behavior that Task 1's config already produces, so each should PASS on its first run. A failure is a real defect: stop and report it. Do not adjust the assertion.

- [ ] **Step 1: Write the tests**

```python
async def test_email_variant_applies_exif_orientation_before_capping() -> None:
    received = await _run_publish(_jpeg_bytes(4000, 3000, orientation=6), "test.jpg")
    with Image.open(BytesIO(received["email"]["bytes"])) as img:
        assert img.size == (2048, 2730)

async def test_email_variant_at_exact_width_is_byte_identical() -> None:
    source = _jpeg_bytes(2048, 1000)
    assert (await _run_publish(source, "test.jpg"))["email"]["bytes"] == source

async def test_email_variant_keeps_png_format() -> None:
    received = await _run_publish(_png_bytes(3000, 1000), "test.png")
    with Image.open(BytesIO(received["email"]["bytes"])) as img:
        assert img.format == "PNG" and img.size[0] == 2048

async def test_email_variant_render_failure_falls_back_to_source(monkeypatch, caplog) -> None:
    # Patch publisher_v2.utils.images.ensure_max_width with a wrapper that raises
    # OSError when ".email" is in out_path and otherwise calls the real function.
    source = _jpeg_bytes(3000, 2000)
    received = await _run_publish(source, "test.jpg")  # asserts result.success
    assert received["email"]["bytes"] == source
    assert received["telegram"]["width"] == 1280
    # Some WARNING record mentions both "publish_variant_render_failed" and "email".

async def test_email_variant_of_large_jpeg_is_under_quarter_of_source() -> None:
    source = _jpeg_bytes(6000, 4000)  # noise content (seeded random.Random(130).randbytes), so the source is large
    email = (await _run_publish(source, "test.jpg"))["email"]["bytes"]
    with Image.open(BytesIO(email)) as img:
        assert img.size == (2048, 1365)
    assert len(email) < len(source) * 0.25

async def test_preview_mode_renders_no_publish_variants(monkeypatch) -> None:
    # Spy on publisher_v2.utils.images.ensure_max_width; run
    # execute(preview_mode=True) with the two recording publishers.
    # Assert: spy call count == 0, received == {}.
```
Review Focus tests:
```python
async def test_email_variant_handles_cmyk_jpeg() -> None:          # _jpeg_bytes(3000, 2000, mode="CMYK") -> JPEG, (2048, 1365)
async def test_email_variant_keeps_png_alpha() -> None:            # _png_bytes(3000, 1000, mode="RGBA") -> PNG, mode "RGBA", width 2048
async def test_email_variant_rotated_under_width_is_copied() -> None:  # _jpeg_bytes(3000, 2000, orientation=6) -> bytes == source
```
`_jpeg_bytes` must make noise content only for the AC7 test. Use a `noise: bool = False` keyword, so the other tests stay fast.

- [ ] **Step 2: Run them**

Run: `uv run pytest publisher_v2/tests/test_publish_variants.py -v`
Expected: all PASS. A FAIL means stop and report; do not change the assertion.

- [ ] **Step 3: Reword the stale text**

- `test_publish_variants.py` module docstring: "Telegram gets the 1280-wide variant, email a 2048-wide one (PUB-130); an image already within a width is passed through unchanged."
- The comment in `test_each_publisher_gets_its_own_variant` becomes: "2000 px is under email's 2048 cap — it must receive the original bytes."
- The comment in `test_source_temp_file_unchanged_and_variants_cleaned_up` becomes: "Under the email cap, so email's variant is a byte copy of the source."
- `_render_publish_variants` docstring: replace "(e.g. email)" with "(e.g. generic)".

- [ ] **Step 4: Run all gates**

Run: `uv run ruff format --check . && uv run ruff check . && uv run mypy publisher_v2/src --ignore-missing-imports && uv run pytest -v --cov --cov-report=term-missing`
Expected: zero reformats, zero lint errors, zero mypy errors, all tests pass, coverage ≥85%.

- [ ] **Step 5: Commit**

```bash
git add publisher_v2/tests/test_publish_variants.py publisher_v2/src/publisher_v2/core/workflow.py
git commit -m "Pin email variant edges and fix wording that said email gets the original (PUB-130)"
```

### After both tasks

- Write `docs_v2/roadmap/PUB-130_summary.md`: files changed, AC-to-test mapping (handoff names plus the three Review Focus tests), gate results, and AC10 (no issue).
- After deploy, check the first `323A…` post's email attachment by hand: expect under 4 MB.
