"""Pydantic request/response models for the web admin JSON API.

These shapes are the wire contract consumed by the single-page admin UI, so
fields are additive-only: new optional fields are fine, renames and removals
break deployed browsers. Nothing here may carry secret material.
"""

from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, StringConstraints


class ImageListResponse(BaseModel):
    """Filenames of the images currently available for curation, plus their count."""

    filenames: list[str]
    count: int


class DeliveryState(BaseModel):
    """What the publish record of one platform says about an image.

    ``token`` is set only when an operator has to check the platform (``unconfirmed``). It is
    opaque and names one delivery of one version of the image.
    """

    status: Literal["published", "failed", "unconfirmed", "busy"]
    token: str | None = None


class ImageResponse(BaseModel):
    """One image and everything the UI needs to render it without a second call.

    ``temp_url`` is a short-lived storage link to the original, not a permanent
    address. It is set for admin sessions only and ``None`` otherwise.
    ``has_sidecar`` says whether analysis metadata already exists; when it does,
    ``caption``/``sd_caption``/``caption_generated`` are populated from the
    sidecar so the grid can show captions without re-running the AI.
    ``delivery`` is set for admin sessions only; ``None`` also means that the
    state is not known.
    """

    filename: str
    temp_url: str | None
    thumbnail_url: str | None = None
    sha256: str | None = None
    caption: str | None = None
    sd_caption: str | None = None
    metadata: dict[str, Any] | None = None
    has_sidecar: bool
    # #147: generated per-platform captions from the sidecar, shown without re-analyzing.
    caption_generated: dict[str, str] | None = None
    # #147: caption length limit per enabled platform, so the editors can count before Analyze.
    platform_limits: dict[str, int] | None = None
    delivery: dict[str, DeliveryState] | None = None


class AnalysisResponse(BaseModel):
    """Result of analyzing one image and generating its captions.

    ``platform_captions`` holds the per-platform text the publish call expects;
    ``sidecar_written`` reports whether the analysis was persisted alongside the
    image, and ``cached`` whether it was served from an existing sidecar instead
    of a fresh AI run.
    """

    filename: str
    description: str
    mood: str
    tags: list[str]
    nsfw: bool
    caption: str
    sd_caption: str | None = None
    alt_text: str | None = None
    sidecar_written: bool = False
    platform_captions: dict[str, str] | None = None
    # #147: caption length limit per enabled platform, for the per-platform editors.
    platform_limits: dict[str, int] | None = None
    # #80: True when the caption was served from the sidecar cache rather than
    # a fresh AI run. Default False keeps the response backward compatible.
    cached: bool = False
    # PUB-139: platform -> rule name (services/caption_judge.py) when its caption broke a rule
    # because no draft passed them all. Never set on a cached answer.
    broken_rules: dict[str, str] | None = None


_PlatformName = Annotated[str, StringConstraints(max_length=32)]
_CaptionText = Annotated[str, StringConstraints(max_length=4096)]


class PublishRequest(BaseModel):
    """Body of a publish request: which platforms, and with what caption text.

    ``platforms`` may be omitted; otherwise it must name exactly the enabled
    platforms. Prefer ``captions``, which must cover them too; the single
    ``caption`` field is the legacy form applied to all of them.
    ``finish_only`` archives an image that every platform already has, and is
    refused when anything would still have to be sent.
    """

    platforms: list[_PlatformName] | None = Field(default=None, max_length=10)
    # Legacy: one caption for every platform.
    caption: _CaptionText | None = None
    # #147: per-platform captions (platform name -> text); wins over ``caption``.
    captions: dict[_PlatformName, _CaptionText] | None = Field(default=None, max_length=10)
    finish_only: bool = False


class DeliveryChoiceRequest(BaseModel):
    """What the operator found on a platform whose delivery is unconfirmed."""

    platform: _PlatformName
    choice: Literal["arrived", "send_again"]
    token: Annotated[str, StringConstraints(max_length=128)]


class PublishResponse(BaseModel):
    """Outcome of a publish attempt, per platform.

    ``results`` maps platform name to ``success``, ``post_id``, ``error``, ``status``
    and ``retryable`` (ARCHITECTURE.md lists the statuses).
    ``any_success`` is true when at least one platform accepted the post,
    ``partial`` when another one did not, and ``archived`` whether the image was
    moved out of the source folder afterwards. ``error`` says why nothing was sent.
    ``delivery`` is the state for an image that is still in the folder.
    """

    filename: str
    results: dict[str, dict[str, Any]]
    archived: bool
    any_success: bool
    partial: bool = False
    error: str | None = None
    delivery: dict[str, DeliveryState] | None = None


class ErrorResponse(BaseModel):
    """Error body returned for non-2xx API responses; ``detail`` is optional context."""

    error: str
    detail: str | None = None


class AdminStatusResponse(BaseModel):
    """Whether the current session is authenticated as admin.

    ``admin`` is false both for anonymous callers and for machine clients using
    header auth only, since header auth never grants admin. ``error`` carries a
    non-fatal reason (for example admin login being unconfigured).
    """

    admin: bool
    error: str | None = None


class CurationResponse(BaseModel):
    """Result of a curation action on one image.

    ``action`` is ``"keep"``, ``"remove"`` or ``"delete"``.
    ``destination_folder`` is the folder the image was moved into, and is empty
    for ``"delete"``, which has no destination. ``preview_only`` is true when
    the action was reported but deliberately not carried out.
    """

    filename: str
    action: str  # "keep" or "remove"
    destination_folder: str
    preview_only: bool = False


class VoiceProfileResponse(BaseModel):
    """PUB-029: response shape for GET /api/config/voice-profile."""

    voice_profile: list[str] | None = None
    enabled: bool = False
    # PUB-050 AC5: this setter is process-local; there is no orchestrator
    # write-back path, so the response says so and names the durable field.
    persisted: bool = False
    orchestrator_field: str = "content.voice_profile"


class VoiceProfileUpdateRequest(BaseModel):
    """PUB-029: request body for POST /api/config/voice-profile."""

    # The entry-count rule lives in ContentConfig and answers 400; this bounds each entry.
    voice_profile: list[Annotated[str, StringConstraints(max_length=2200)]]
