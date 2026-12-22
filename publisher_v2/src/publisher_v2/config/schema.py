"""Pydantic models for the validated application configuration tree."""

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class DropboxConfig(BaseModel):
    """Dropbox storage credentials and the folder layout used for curation."""

    model_config = ConfigDict(hide_input_in_errors=True)

    app_key: str = Field(..., description="Dropbox application key")
    app_secret: str = Field(..., description="Dropbox application secret")
    refresh_token: str = Field(..., description="OAuth2 refresh token")
    image_folder: str = Field(..., description="Source image folder path in Dropbox")
    archive_folder: str = Field(default="archive", description="Archive folder name (relative)")
    folder_keep: str = Field(
        default="keep",
        description="Subfolder name under image_folder for Keep curation moves",
    )
    folder_remove: str = Field(
        default="reject",
        description="Subfolder name under image_folder for Remove curation moves (alias for legacy folder_reject)",
    )

    @field_validator("image_folder")
    @classmethod
    def validate_folder_path(cls, v: str) -> str:
        """Require an absolute Dropbox path; raise ValueError when it has no leading slash."""
        if not v.startswith("/"):
            raise ValueError("Dropbox folder path must start with /")
        return v


class StoragePathConfig(BaseModel):
    """Provider-agnostic storage paths. Works for both Dropbox and managed storage."""

    model_config = ConfigDict(hide_input_in_errors=True)

    image_folder: str = Field(..., description="Root path for images")
    archive_folder: str = Field(default="archive", description="Archive path")
    folder_keep: str | None = Field(default="keep", description="Keep subfolder")
    folder_remove: str | None = Field(default="reject", description="Remove subfolder")

    @field_validator("archive_folder", "folder_keep", "folder_remove")
    @classmethod
    def reject_thumbnail_store_name(cls, v: str | None) -> str | None:
        """Reject ``_thumbs`` (any case) as a folder name: it holds the R2 thumbnail store (PUB-092)."""
        if v is not None and v.strip("/").rsplit("/", 1)[-1].lower() == "_thumbs":
            raise ValueError("'_thumbs' is reserved for the thumbnail store and cannot be a curation folder")
        return v


class ManagedStorageConfig(BaseModel):
    """S3-compatible managed storage configuration (Cloudflare R2, AWS S3, MinIO)."""

    model_config = ConfigDict(hide_input_in_errors=True)

    access_key_id: str = Field(..., description="S3 access key ID")
    secret_access_key: str = Field(..., description="S3 secret access key")
    endpoint_url: str = Field(..., description="S3-compatible endpoint URL")
    bucket: str = Field(..., description="S3 bucket name")
    region: str = Field(default="auto", description="S3 region")


class ModelLifecycle(BaseModel):
    """Advisory lifecycle metadata for an OpenAI model (PUB-040)."""

    model_config = ConfigDict(hide_input_in_errors=True)

    warning: str
    shutdown_date: str
    recommended_replacement: str
    severity: str

    @field_validator("severity")
    @classmethod
    def validate_severity(cls, v: str) -> str:
        """Restrict severity to info/warning/critical; raise ValueError otherwise."""
        allowed = {"info", "warning", "critical"}
        if v not in allowed:
            raise ValueError(f"severity must be one of {allowed}, got '{v}'")
        return v


# Built-in default models (PUB-129): the only place they are written; the env loader reads them.
DEFAULT_VISION_MODEL = "gpt-6-luna"
DEFAULT_CAPTION_MODEL = "gpt-6-luna"


class OpenAIConfig(BaseModel):
    """OpenAI credentials, per-task models, prompts and the vision cost knobs.

    Vision and caption use separate models for a quality/cost balance; the
    ``sd_caption_*`` fields configure the Stable-Diffusion sidecar pass and fall
    back to the plain prompts/model when unset.
    """

    model_config = ConfigDict(hide_input_in_errors=True)

    # In orchestrator mode, api_key may be resolved lazily; loader still requires it.
    api_key: str | None = Field(default=None, description="OpenAI API key")

    # Separate models for optimal quality/cost balance
    vision_model: str = Field(
        default=DEFAULT_VISION_MODEL,
        description="OpenAI model for image vision analysis",
    )
    caption_model: str = Field(
        default=DEFAULT_CAPTION_MODEL,
        description="OpenAI model for caption generation",
    )
    # Stable-Diffusion style caption sidecar feature flags and options
    sd_caption_enabled: bool = Field(
        default=True,
        description="Enable generation of Stable-Diffusion-ready sidecar caption",
    )
    sd_caption_single_call_enabled: bool = Field(
        default=True,
        description="Prefer single caption-model call returning {caption, sd_caption}",
    )
    sd_caption_model: str | None = Field(
        default=None,
        description="Optional override model for SD caption single-call generation",
    )
    sd_caption_system_prompt: str | None = Field(
        default=None,
        description="Optional system prompt override for SD caption generation",
    )
    sd_caption_role_prompt: str | None = Field(
        default=None,
        description="Optional role/user prompt override for SD caption generation",
    )

    # Deprecated: kept for backward compatibility
    model: str | None = Field(
        default=None,
        description="(Deprecated) Single model for both tasks. Use vision_model and caption_model instead.",
    )

    system_prompt: str = Field(
        default="You are a senior social media copywriter. Write authentic, concise, platform-aware captions.",
        description="System prompt used for caption generation",
    )
    role_prompt: str = Field(default="Write a caption for:", description="Role/user prompt prefix")

    # PUB-040: Advisory lifecycle metadata (observability only)
    vision_model_lifecycle: ModelLifecycle | None = Field(
        default=None, description="Advisory lifecycle metadata for vision model"
    )
    caption_model_lifecycle: ModelLifecycle | None = Field(
        default=None, description="Advisory lifecycle metadata for caption model"
    )

    # #84 (PERF-1): explicit HTTP timeout for OpenAI calls. SDK retries are
    # disabled (max_retries=0); tenacity in services/ai.py is the only retry layer.
    request_timeout_seconds: float = Field(
        default=60.0,
        gt=0,
        description="Overall HTTP timeout in seconds for each OpenAI request (connect timeout is fixed at 5s)",
    )

    # PUB-041: Vision cost optimization
    # PUB-104: high/2048 by default (owner decision 2026-12-04); the orchestrator does not
    # project these fields, so tenants run on the default.
    vision_max_dimension: int = Field(
        default=2048,
        description="Longest side in pixels for vision input. 0 disables resize (legacy: send presigned URL).",
    )
    vision_detail: str = Field(
        default="high",
        description="OpenAI vision 'detail' parameter (low|high|auto).",
    )
    vision_fallback_enabled: bool = Field(
        default=True,
        description="Run one more vision pass when the model's reply is unusable. Request errors never trigger it.",
    )
    vision_fallback_max_dimension: int = Field(
        default=2048,
        description="Longest side in pixels for the fallback vision call. 0 disables resize on fallback.",
    )
    vision_fallback_detail: str = Field(
        default="high",
        description="OpenAI vision 'detail' parameter for the fallback call (low|high|auto).",
    )

    @field_validator("vision_detail", "vision_fallback_detail")
    @classmethod
    def validate_vision_detail(cls, v: str) -> str:
        """Restrict the vision ``detail`` parameter to low/high/auto."""
        allowed = {"low", "high", "auto"}
        if v not in allowed:
            raise ValueError(f"vision detail must be one of {allowed}, got '{v}'")
        return v

    @field_validator("api_key")
    @classmethod
    def validate_api_key(cls, v: str | None) -> str | None:
        """Check the key shape (``sk-`` prefix); None is allowed for lazy resolution.

        The key value is never echoed in the error message.
        """
        if v is None:
            return v
        if not v.startswith("sk-"):
            raise ValueError("Invalid OpenAI API key format")
        return v

    @field_validator("vision_model", "caption_model")
    @classmethod
    def validate_model_names(cls, v: str) -> str:
        """Validate model-name shape only (#81): non-empty, printable ASCII, no whitespace.

        No prefix allow-list — newer OpenAI model families must be configurable
        without a code change. Lifecycle warnings (PUB-040) handle deprecations.
        """
        candidate = v.strip()
        if not candidate:
            raise ValueError("Model name must be non-empty")
        if any(ch.isspace() for ch in candidate):
            raise ValueError(f"Model '{v}' must not contain whitespace")
        if not all(32 < ord(ch) < 127 for ch in candidate):
            raise ValueError(f"Model '{v}' must be printable ASCII")
        return candidate


class PlatformsConfig(BaseModel):
    """Which publishers are enabled; all default to off."""

    model_config = ConfigDict(hide_input_in_errors=True)

    telegram_enabled: bool = False
    email_enabled: bool = False


class TelegramConfig(BaseModel):
    """Telegram bot credentials and the target channel/chat."""

    model_config = ConfigDict(hide_input_in_errors=True)

    # In orchestrator mode, bot_token may be resolved lazily; env-loader still requires it.
    bot_token: str | None = Field(default=None, description="Telegram bot token")
    channel_id: str = Field(..., description="Telegram channel/chat id")


class EmailConfig(BaseModel):
    """SMTP settings for the email publisher, including the FetLife subject rules."""

    model_config = ConfigDict(hide_input_in_errors=True)

    sender: str = Field(..., description="Sender email address")
    recipient: str = Field(..., description="Recipient email address")
    # In orchestrator mode, password may be resolved lazily; env-loader still requires it.
    password: str | None = Field(default=None, description="Email (app) password")
    smtp_server: str = Field(default="smtp.gmail.com")
    smtp_port: int = Field(default=587)
    # #97 stage 3: previously-dead orchestrator email_server fields, now wired.
    use_tls: bool = Field(default=True, description="Issue STARTTLS before login (email_server.use_tls)")
    smtp_username: str | None = Field(
        default=None, description="SMTP login user (email_server.username); falls back to sender"
    )
    # Confirmation after service email is sent (recipients: admin login emails when configured, else SMTP sender)
    confirmation_to_sender: bool = Field(
        default=True,
        description="Send a confirmation copy; recipients are Auth0 admin allowlist emails when set, else sender",
    )
    confirmation_tags_count: int = Field(default=5, description="How many descriptive tags to include in confirmation")
    confirmation_tags_nature: str = Field(
        default="short, lowercase, human-friendly topical nouns; no hashtags; no emojis",
        description="Guidance for how tags should look in the confirmation email",
    )
    # Where to place the caption for email-based services (FetLife expects subject)
    caption_target: str = Field(
        default="subject",
        description="Where to place the caption: subject | body | both",
    )
    # Optional subject prefix per FetLife rules: Private:/Avatar:/normal
    subject_mode: str = Field(
        default="normal",
        description="Subject mode/prefix: normal | private | avatar",
    )

    @field_validator("caption_target")
    @classmethod
    def validate_caption_target(cls, v: str) -> str:
        """Normalize caption_target to lowercase and restrict it to subject/body/both."""
        allowed = {"subject", "body", "both"}
        v2 = v.strip().lower()
        if v2 not in allowed:
            raise ValueError(f"caption_target must be one of {allowed}")
        return v2

    @field_validator("subject_mode")
    @classmethod
    def validate_subject_mode(cls, v: str) -> str:
        """Normalize subject_mode to lowercase and restrict it to normal/private/avatar."""
        allowed = {"normal", "private", "avatar"}
        v2 = v.strip().lower()
        if v2 not in allowed:
            raise ValueError(f"subject_mode must be one of {allowed}")
        return v2


class ContentConfig(BaseModel):
    """Tenant content settings: hashtags, archiving, debug and the voice profile."""

    model_config = ConfigDict(hide_input_in_errors=True)

    hashtag_string: str = Field(default="", description="Hashtags to append")
    archive: bool = Field(default=True, description="Archive after posting")
    debug: bool = Field(default=False, description="Debug mode")
    voice_profile: list[str] | None = Field(default=None, description="Operator example captions for few-shot tone")
    voice_profile_tags: dict[str, list[str]] | None = Field(
        default=None,
        description="PUB-050: platform name -> subset of voice_profile preferred for that platform",
    )

    @field_validator("voice_profile")
    @classmethod
    def validate_voice_profile(cls, v: list[str] | None) -> list[str] | None:
        """Allow at most 20 example captions, each non-blank; None means unset."""
        if v is None:
            return v
        if len(v) > 20:
            raise ValueError("voice_profile may contain at most 20 examples")
        if any(not s.strip() for s in v):
            raise ValueError("voice_profile entries must be non-empty strings")
        return v


class CaptionFileConfig(BaseModel):
    """Configuration for caption sidecar files.

    - extended_metadata_enabled controls Phase 2 contextual metadata output.
    Phase 1 identity/version metadata is always included when sd_caption exists.
    """

    model_config = ConfigDict(hide_input_in_errors=True)

    extended_metadata_enabled: bool = Field(
        default=False,
        description="Enable Phase 2 extended contextual metadata (pose, lighting, materials, art_style, tags, moderation)",
    )
    artist_alias: str | None = Field(
        default=None,
        description="Artist/photographer alias to include in caption file metadata",
    )


class FeaturesConfig(BaseModel):
    """Feature flags for the workflow and the web UI.

    Fields left unset stay out of ``model_fields_set``, which is how
    ``ApplicationConfig`` tells a derived default from an operator-set value.
    """

    model_config = ConfigDict(hide_input_in_errors=True)

    analyze_caption_enabled: bool = Field(
        default=True,
        description="Enable AI vision analysis and caption generation feature",
    )
    publish_enabled: bool = Field(
        default=True,
        description="Enable publishing feature (all platforms)",
    )
    keep_enabled: bool = Field(
        default=True,
        description="Enable Keep curation action in web/CLI flows",
    )
    remove_enabled: bool = Field(
        default=True,
        description="Enable Remove curation action in web/CLI flows",
    )
    delete_enabled: bool = Field(
        default=False,
        description="Enable permanent delete button in image review workflow (admin only)",
    )
    auto_view_enabled: bool = Field(
        default=False,
        description="Allow random images to be viewed without admin login in the web UI",
    )
    library_enabled: bool = Field(
        default=False,
        description="Enable admin library management panel (auto-enabled for managed storage instances)",
    )
    alt_text_enabled: bool = Field(default=True, description="Enable AI alt-text generation (PUB-026)")
    smart_hashtags_enabled: bool = Field(default=True, description="Enable smart hashtag generation (PUB-028)")
    voice_matching_enabled: bool = Field(
        default=False, description="Enable voice profile injection for caption tone matching"
    )
    storage_ops_metering_enabled: bool = Field(
        default=False,
        description="Emit R2 storage_ops_requests usage events to the orchestrator (PUB-045)",
    )


class WebConfig(BaseModel):
    """Optional configuration for the web interface.

    For MVP we primarily rely on environment variables, but this model
    allows typed access and future INI-based overrides.
    """

    model_config = ConfigDict(hide_input_in_errors=True)

    enabled: bool = Field(
        default=False,
        description="Enable the web interface",
    )
    host: str = Field(
        default="0.0.0.0",  # nosec B104 — the platform terminates TLS and routes to the dyno/container
        description="Host interface for the web server",
    )
    port: int = Field(
        default=8000,
        description="Port for the web server when run directly (Heroku sets PORT env)",
    )
    auth_enabled: bool = Field(
        default=True,
        description="Require authentication for mutating web API actions",
    )
    auth_token: str | None = Field(
        default=None,
        description="Optional bearer token for API auth",
    )
    auth_user: str | None = Field(
        default=None,
        description="Optional basic auth username for API auth",
    )
    auth_pass: str | None = Field(
        default=None,
        description="Optional basic auth password for API auth",
    )
    admin_cookie_ttl_seconds: int = Field(
        default=3600,
        description="TTL for admin-mode cookie in seconds (MVP default ~1h)",
    )


class Auth0Config(BaseModel):
    """Configuration for Auth0 OIDC integration.

    Loaded primarily from AUTH0_* environment variables.
    """

    model_config = ConfigDict(hide_input_in_errors=True)

    domain: str = Field(..., description="Auth0 domain (e.g. tenant.auth0.com)")
    client_id: str = Field(..., description="Auth0 Client ID")
    client_secret: str = Field(..., description="Auth0 Client Secret")
    audience: str | None = Field(default=None, description="Auth0 API Audience (optional)")
    callback_url: str | None = Field(
        default=None,
        description="Optional static callback URL fallback (dynamic callback is derived from request Host)",
    )
    admin_emails: str = Field(
        default="",
        description=(
            "Comma-separated list of allowed emails. In orchestrator mode, this may be "
            "overridden per-tenant from runtime config (auth.allowed_emails)."
        ),
    )

    @property
    def admin_emails_list(self) -> list[str]:
        """Parse admin_emails CSV string into a list of emails, stripping whitespace."""
        if not self.admin_emails:
            return []
        return [e.strip() for e in self.admin_emails.split(",") if e.strip()]


class ApplicationConfig(BaseModel):
    """Root config: storage, AI, publishers, content, features and web/auth settings.

    Exactly one storage provider (``dropbox`` or ``managed``) must be set.
    """

    model_config = ConfigDict(hide_input_in_errors=True)

    dropbox: DropboxConfig | None = None
    managed: ManagedStorageConfig | None = None
    storage_paths: StoragePathConfig
    openai: OpenAIConfig
    platforms: PlatformsConfig
    features: FeaturesConfig = FeaturesConfig()
    telegram: TelegramConfig | None = None
    email: EmailConfig | None = None
    content: ContentConfig
    captionfile: CaptionFileConfig = CaptionFileConfig()
    web: WebConfig = WebConfig()
    auth0: Auth0Config | None = None

    @model_validator(mode="after")
    def default_voice_matching_from_profile(self) -> "ApplicationConfig":
        """#82: voice matching defaults ON when the tenant has a voice profile.

        Precedence: explicit flag > profile-derived default. An explicit
        ``voice_matching_enabled`` value (either way: ``FEATURE_VOICE_MATCHING`` in
        env-first mode, ``features.voice_matching_enabled`` sent by the
        orchestrator) always wins; only an unset flag flips to True when
        ``content.voice_profile`` is set. Both loaders omit the field when it was
        not given, so it stays out of ``model_fields_set`` (#131).
        """
        if (
            self.content is not None
            and getattr(self.content, "voice_profile", None)
            and "voice_matching_enabled" not in self.features.model_fields_set
        ):
            self.features.voice_matching_enabled = True
            # Assignment marks the field in model_fields_set, which would make
            # this derived value indistinguishable from one an operator set —
            # and the web endpoint that re-derives on a profile change reads
            # exactly that. Keep "derived" spelled as "unset" everywhere.
            self.features.model_fields_set.discard("voice_matching_enabled")
        return self

    @model_validator(mode="after")
    def validate_storage_provider(self) -> "ApplicationConfig":
        """Require exactly one storage provider: dropbox or managed, never both or neither."""
        if self.dropbox is None and self.managed is None:
            raise ValueError("Exactly one storage provider must be set: dropbox or managed")
        if self.dropbox is not None and self.managed is not None:
            raise ValueError("Only one storage provider can be set: dropbox or managed (not both)")
        return self
