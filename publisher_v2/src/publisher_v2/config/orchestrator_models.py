"""Pydantic models for the orchestrator runtime-config payload.

These mirror the control plane's ``GET /v1/runtime/by-host`` response (schema
v2; see ``docs/02_Architecture/publisher-v2-service-api.md`` in the orchestrator
repo). Every model allows extra fields so a newer orchestrator can add keys
without breaking a deployed instance — the orchestrator owns the contract.

The payload is non-secret: secret material is referenced by opaque
``*_ref`` / ``credentials_ref`` strings that are resolved separately through
``POST /v1/credentials/resolve``.
"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class OrchestratorAuth(BaseModel):
    """Tenant-scoped auth/authorization metadata delivered in schema v2 runtime config.

    Notes:
    - No secrets should ever be included here (no Auth0 client_secret).
    - Publisher treats this primarily as an authorization allowlist + enable/disable flag.
    """

    model_config = ConfigDict(extra="allow", hide_input_in_errors=True)

    provider: str | None = None
    enabled: bool = False
    domain: str | None = None
    client_id: str | None = None
    audience: str | None = None
    allowed_emails: list[str] = Field(default_factory=list)


class OrchestratorFeatures(BaseModel):
    """Per-tenant feature flags gating publish, analyze and curation actions.

    ``voice_matching_enabled`` is deliberately tri-state: ``None`` means the
    tenant never set it, and Publisher then derives it from
    ``content.voice_profile`` (see ``feature_kwargs``).
    """

    model_config = ConfigDict(extra="allow", hide_input_in_errors=True)

    publish_enabled: bool = False
    analyze_caption_enabled: bool = False
    keep_enabled: bool = True
    remove_enabled: bool = True
    auto_view_enabled: bool = False
    alt_text_enabled: bool = True
    smart_hashtags_enabled: bool = True
    # #131: null (or absent) means the tenant never set it; Publisher then derives it
    # from content.voice_profile. Matches the schema reference (bool | null).
    voice_matching_enabled: bool | None = None
    storage_ops_metering_enabled: bool = False


class OrchestratorStoragePaths(BaseModel):
    """Folder layout inside the tenant's storage.

    ``root`` is the source folder images are drawn from. The optional
    ``archive``/``keep``/``remove`` destinations fall back to Publisher defaults
    when the orchestrator does not pin them.
    """

    model_config = ConfigDict(extra="allow", hide_input_in_errors=True)

    root: str
    archive: str | None = None
    keep: str | None = None
    remove: str | None = None


class OrchestratorStorage(BaseModel):
    """Storage backend selection: provider, secret reference and folder paths."""

    model_config = ConfigDict(extra="allow", hide_input_in_errors=True)

    provider: str
    credentials_ref: str
    paths: OrchestratorStoragePaths


class OrchestratorPublisher(BaseModel):
    """One configured publish target.

    ``type`` selects the Publisher implementation (telegram, email)
    while ``id`` names this instance of it, so a tenant can configure several of
    the same type. ``config`` holds the non-secret, type-specific settings.
    """

    model_config = ConfigDict(extra="allow", hide_input_in_errors=True)

    id: str
    type: str
    enabled: bool = True
    credentials_ref: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)


class OrchestratorEmailServer(BaseModel):
    """SMTP transport settings for the email publisher.

    Non-secret only: ``password_ref`` is an opaque credential reference, never
    the password itself.
    """

    model_config = ConfigDict(extra="allow", hide_input_in_errors=True)

    host: str
    port: int = 587
    use_tls: bool = True
    from_email: str
    username: str | None = None
    password_ref: str | None = None


class OrchestratorAI(BaseModel):
    """Model selection and prompt overrides for vision and caption generation.

    Every field is optional; ``None`` means "keep the Publisher default" rather
    than "disable". The ``vision_*`` fields (PUB-041) tune cost by capping the
    uploaded image dimension and the requested detail level, with an optional
    cheaper fallback pass.
    """

    model_config = ConfigDict(extra="allow", hide_input_in_errors=True)

    credentials_ref: str | None = None
    vision_model: str | None = None
    caption_model: str | None = None
    system_prompt: str | None = None
    role_prompt: str | None = None
    sd_caption_enabled: bool | None = None
    sd_caption_single_call_enabled: bool | None = None
    sd_caption_model: str | None = None
    sd_caption_system_prompt: str | None = None
    sd_caption_role_prompt: str | None = None
    vision_model_lifecycle: dict[str, Any] | None = None
    caption_model_lifecycle: dict[str, Any] | None = None
    # PUB-041: vision cost optimization
    vision_max_dimension: int | None = None
    vision_detail: str | None = None
    vision_fallback_enabled: bool | None = None
    vision_fallback_max_dimension: int | None = None
    vision_fallback_detail: str | None = None


class OrchestratorCaptionFile(BaseModel):
    """Sidecar/caption-file options: extended metadata and the artist alias to stamp."""

    model_config = ConfigDict(extra="allow", hide_input_in_errors=True)

    extended_metadata_enabled: bool | None = None
    artist_alias: str | None = None


class OrchestratorConfirmation(BaseModel):
    """Settings for the confirmation email sent back after a publish."""

    model_config = ConfigDict(extra="allow", hide_input_in_errors=True)

    confirmation_to_sender: bool | None = None
    confirmation_tags_count: int | None = None
    confirmation_tags_nature: str | None = None


class OrchestratorContent(BaseModel):
    """Content-shaping settings: hashtags, archiving, debug output and voice profile.

    ``voice_profile`` doubles as the implicit switch for voice matching when
    ``features.voice_matching_enabled`` is unset.
    """

    model_config = ConfigDict(extra="allow", hide_input_in_errors=True)

    hashtag_string: str | None = None
    archive: bool | None = None
    debug: bool | None = None
    voice_profile: list[str] | None = None
    voice_profile_tags: dict[str, list[str]] | None = None


class OrchestratorConfigV1(BaseModel):
    """Schema v1 runtime config: features and storage only.

    Retained as the base class of ``OrchestratorConfigV2``; v1 payloads
    themselves are no longer accepted (#97 stage 4).
    """

    model_config = ConfigDict(extra="allow", hide_input_in_errors=True)

    features: OrchestratorFeatures
    storage: OrchestratorStorage


class OrchestratorConfigV2(OrchestratorConfigV1):
    """Schema v2 runtime config: the v1 core plus auth, publishers, AI and content.

    Every block added over v1 is optional, so a tenant that configures nothing
    falls back to Publisher defaults.
    """

    model_config = ConfigDict(extra="allow", hide_input_in_errors=True)

    auth: OrchestratorAuth | None = None
    publishers: list[OrchestratorPublisher] = Field(default_factory=list)
    email_server: OrchestratorEmailServer | None = None
    ai: OrchestratorAI | None = None
    captionfile: OrchestratorCaptionFile | None = None
    confirmation: OrchestratorConfirmation | None = None
    content: OrchestratorContent | None = None


class OrchestratorRuntimeResponse(BaseModel):
    """Envelope returned by ``GET /v1/runtime/by-host``.

    ``schema_version`` selects which config model ``config`` parses as.
    ``config_version`` identifies the revision, for cache invalidation, and
    ``ttl_seconds`` is how long the caller may serve this payload from cache.
    """

    model_config = ConfigDict(extra="allow", hide_input_in_errors=True)

    schema_version: int = 1
    tenant: str
    app_type: str
    config_version: str
    ttl_seconds: int = 600
    config: dict[str, Any]


def feature_kwargs(features: OrchestratorFeatures) -> dict[str, Any]:
    """Return FeaturesConfig kwargs for an orchestrator features block.

    #131: `voice_matching_enabled` counts as explicit only when the
    orchestrator sent a bool. Absent or null drops the key entirely, which
    leaves it out of `model_fields_set` so the ApplicationConfig validator can
    derive it from `content.voice_profile`.

    Other flags keep the orchestrator model's defaults, so `exclude_unset` is
    deliberately not used — it would silently unset `publish_enabled`.
    """
    values: dict[str, Any] = features.model_dump()
    if features.voice_matching_enabled is None:
        values.pop("voice_matching_enabled", None)
    return values
