"""Frozen dataclasses for the publish pipeline: analysis, caption spec, results."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from publisher_v2.config.schema import ApplicationConfig


@dataclass(frozen=True, slots=True)
class AIUsage:
    """Token accounting returned alongside one OpenAI response, used for metering."""

    response_id: str
    total_tokens: int
    prompt_tokens: int
    completion_tokens: int


@dataclass(frozen=True, slots=True)
class ImageAnalysis:
    """Structured result of the vision pass over a single image.

    Only ``description`` and ``mood`` are guaranteed; every other field is
    optional so that older analyses (and cheaper models that omit detail) stay
    loadable. The caption-facing fields (``sensory_detail``, ``mood_note``, #138)
    feed the caption prompt only and are never written to SD/sidecar metadata.
    """

    description: str
    mood: str
    tags: list[str] = field(default_factory=list)
    nsfw: bool = False
    safety_labels: list[str] = field(default_factory=list)
    sd_caption: str | None = None
    # Optional detailed fields for richer analysis (backward-compatible)
    subject: str | None = None
    style: str | None = None
    lighting: str | None = None
    camera: str | None = None
    clothing_or_accessories: str | None = None
    aesthetic_terms: list[str] = field(default_factory=list)
    pose: str | None = None
    composition: str | None = None
    background: str | None = None
    color_palette: str | None = None
    alt_text: str | None = None
    # #81 (CAP-4): one concrete, unusual, specific visual detail (≤ 20 words)
    distinctive_detail: str | None = None
    # #138: caption-facing fields (warm, adult register). Fed to the caption
    # prompt first; never written to the SD/sidecar metadata.
    sensory_detail: list[str] = field(default_factory=list)
    mood_note: str | None = None


@dataclass(frozen=True, slots=True)
class CaptionSpec:
    """Per-platform caption constraints resolved from the prompt registry and tenant config."""

    platform: str
    style: str
    hashtags: str
    max_length: int
    examples: tuple[str, ...] = ()
    guidance: str = ""
    smart_hashtags: bool = False
    # #138: "question" | "statement" | "any" — a mandated closing skips the
    # closing-pattern-to-avoid constraint for this platform.
    closing: str = "any"

    @staticmethod
    def for_platforms(config: "ApplicationConfig") -> dict[str, "CaptionSpec"]:
        """Build a CaptionSpec per enabled publisher.

        Style directives come from the platform_captions registry in ai_prompts.yaml.
        Falls back to 'generic' for unknown platforms.
        """
        from publisher_v2.config.static_loader import get_static_config

        registry = get_static_config().ai_prompts.platform_captions
        generic = registry.get("generic")

        specs: dict[str, CaptionSpec] = {}

        platform_enabled = {
            "telegram": config.platforms.telegram_enabled,
            "email": config.platforms.email_enabled,
        }

        # PUB-039: Prepend voice profile examples when voice matching is enabled
        voice_profile_examples: tuple[str, ...] = ()
        if config.features.voice_matching_enabled and config.content.voice_profile:
            voice_profile_examples = tuple(config.content.voice_profile)

        # PUB-028: smart hashtag generation flag, propagated into every spec
        smart_hashtags = bool(config.features.smart_hashtags_enabled)

        for name, enabled in platform_enabled.items():
            if enabled:
                style_cfg = registry.get(name, generic)
                if style_cfg is None:
                    continue
                hashtags = config.content.hashtag_string if style_cfg.hashtags else ""
                # #138: the tenant voice profile is the only source of examples;
                # no static example captions ship with the app.
                specs[name] = CaptionSpec(
                    platform=name,
                    style=style_cfg.style,
                    hashtags=hashtags,
                    max_length=style_cfg.max_length,
                    examples=voice_profile_examples,
                    guidance=style_cfg.guidance,
                    # #138: no hashtag instruction for a platform whose style has none.
                    smart_hashtags=smart_hashtags and style_cfg.hashtags,
                    closing=style_cfg.closing,
                )

        if not specs:
            # No enabled publishers — return generic
            fallback = generic
            if fallback:
                specs["generic"] = CaptionSpec(
                    platform="generic",
                    style=fallback.style,
                    hashtags=config.content.hashtag_string,
                    max_length=fallback.max_length,
                    smart_hashtags=smart_hashtags,
                )
            else:
                specs["generic"] = CaptionSpec(
                    platform="generic",
                    style="minimal_poetic",
                    hashtags=config.content.hashtag_string,
                    max_length=2200,
                    smart_hashtags=smart_hashtags,
                )

        return specs


@dataclass(frozen=True, slots=True)
class PublishResult:
    """Outcome of publishing one image to one platform.

    ``post_id`` is set only on success; ``error`` carries the failure reason
    otherwise. ``ambiguous`` is never true on success: it marks a send that may
    have been delivered although it did not succeed, so it is not repeated
    automatically. Without it a failure means certainly not delivered.
    ``recorded`` is false when the outcome of a send could not be stored.
    ``skipped`` says why this run did not send to the platform at all.
    """

    success: bool
    platform: str
    post_id: str | None = None
    error: str | None = None
    ambiguous: bool = False
    recorded: bool = True
    skipped: Literal["already_published", "unconfirmed", "busy"] | None = None


@dataclass(frozen=True, slots=True)
class WorkflowResult:
    """Outcome of one end-to-end workflow run, including preview-only runs.

    ``partial`` is True when some but not all enabled platforms published (#85).
    The preview fields (``image_analysis``, ``caption_spec``) are populated when
    the run stopped before publishing.
    ``outcome`` is ``nothing_left_to_publish`` when an automatic run had nothing new to
    post (PUB-054), otherwise None.
    """

    success: bool
    image_name: str
    caption: str
    publish_results: dict[str, PublishResult]
    archived: bool
    error: str | None = None
    # #85: True when some but not all enabled platforms published.
    partial: bool = False
    correlation_id: str | None = None
    finished_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    platform_captions: dict[str, str] = field(default_factory=dict)
    # Preview mode fields
    image_analysis: ImageAnalysis | None = None
    caption_spec: CaptionSpec | None = None
    # #96: renamed from dropbox_url — the source URL is backend-agnostic.
    source_url: str | None = None
    sha256: str | None = None
    image_folder: str | None = None
    # PUB-133: why the image was picked; set only in preview.
    pick_reason: str | None = None
    outcome: str | None = None

    @property
    def dropbox_url(self) -> str | None:
        """Deprecated alias for ``source_url`` (#96); kept for one release."""
        return self.source_url
