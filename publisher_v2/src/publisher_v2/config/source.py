"""Resolution of per-request runtime config and credentials.

Two implementations satisfy :class:`ConfigSource`: :class:`EnvConfigSource` builds a
single-tenant config from the environment, and :class:`OrchestratorConfigSource` fetches
per-host config (and resolves opaque credential refs) from the Platform Orchestrator,
caching both and serving stale runtime config when the orchestrator is unreachable.
"""

import logging
import os
import time
import uuid
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Protocol, cast
from urllib.parse import urlsplit

from publisher_v2.config.credential_cache import CredentialCache, SingleFlight
from publisher_v2.config.credentials import (
    CredentialPayload,
    DropboxCredentials,
    ManagedStorageCredentials,
    OpenAICredentials,
    SMTPCredentials,
    TelegramCredentials,
)
from publisher_v2.config.host_utils import normalize_host, validate_host
from publisher_v2.config.loader import load_application_config, resolve_library_enabled_env
from publisher_v2.config.orchestrator_client import OrchestratorClient, prefer_post_default
from publisher_v2.config.orchestrator_models import (
    OrchestratorConfigV2,
    OrchestratorRuntimeResponse,
    feature_kwargs,
)
from publisher_v2.config.runtime_cache import RuntimeConfigCache
from publisher_v2.config.schema import (
    ApplicationConfig,
    Auth0Config,
    CaptionFileConfig,
    ContentConfig,
    DropboxConfig,
    EmailConfig,
    FeaturesConfig,
    ManagedStorageConfig,
    ModelLifecycle,
    OpenAIConfig,
    PlatformsConfig,
    StoragePathConfig,
    TelegramConfig,
)
from publisher_v2.config.web_env import load_web_and_auth0_from_env
from publisher_v2.core.exceptions import (
    ConfigurationError,
    CredentialResolutionError,
    OrchestratorUnavailableError,
    TenantNotFoundError,
    UnsupportedSchemaError,
)
from publisher_v2.utils.logging import current_correlation_id, describe_error, log_json

# Negative cache for hosts the orchestrator does not know (404) or that are not bound to
# publisher_v2. Incident 2026-09-27: a bot scan of custom domains without a tenant turned every
# request into an orchestrator lookup and exhausted its DB connections (TooManyConnectionsError).
NEGATIVE_CACHE_TTL_SECONDS = 60
NEGATIVE_CACHE_MAX_SIZE = 1024

# How long past its freshness expiry a cached runtime config may still be served while the
# orchestrator is unavailable. Past this age the host is not served until the orchestrator answers.
STALE_MAX_AGE_SECONDS = 3600


@dataclass(frozen=True, slots=True)
class RuntimeConfig:
    """Per-request runtime configuration context.

    In env-first mode, tenant/host are synthetic; in orchestrator mode they come
    from the request host and orchestrator response.
    """

    host: str
    tenant: str
    config: ApplicationConfig
    # Optional metadata used by caches and observability
    schema_version: int | None = None
    config_version: str | None = None
    ttl_seconds: int | None = None
    credentials_refs: dict[str, str] | None = None


_source_logger = logging.getLogger("publisher_v2.config.source")

_SEVERITY_TO_LEVEL = {
    "info": logging.INFO,
    "warning": logging.WARNING,
    "critical": logging.ERROR,
}


def _map_lifecycle(lc_dict: dict[str, Any] | None, model_role: str) -> ModelLifecycle | None:
    """Map a raw lifecycle dict to a ModelLifecycle model, returning None on failure."""
    if lc_dict is None:
        return None
    try:
        return ModelLifecycle.model_validate(lc_dict)
    except Exception:
        log_json(_source_logger, logging.WARNING, "model_lifecycle_parse_error", model_role=model_role)
        return None


def apply_orchestrator_ai_to_openai_cfg(ai: Any, openai_cfg: OpenAIConfig) -> None:
    """Map fields from an :class:`OrchestratorAI` payload into an :class:`OpenAIConfig`.

    Mutates ``openai_cfg`` in place. Absent (``None``) fields on ``ai`` leave the
    corresponding ``openai_cfg`` field at its existing value (typically the schema default).

    PUB-040: lifecycle metadata. PUB-041: vision cost optimization fields.
    """
    if ai is None:
        return
    if getattr(ai, "vision_model", None):
        openai_cfg.vision_model = ai.vision_model
    if getattr(ai, "caption_model", None):
        openai_cfg.caption_model = ai.caption_model
    if getattr(ai, "system_prompt", None):
        openai_cfg.system_prompt = ai.system_prompt
    if getattr(ai, "role_prompt", None):
        openai_cfg.role_prompt = ai.role_prompt
    if getattr(ai, "sd_caption_enabled", None) is not None:
        openai_cfg.sd_caption_enabled = bool(ai.sd_caption_enabled)
    if getattr(ai, "sd_caption_single_call_enabled", None) is not None:
        openai_cfg.sd_caption_single_call_enabled = bool(ai.sd_caption_single_call_enabled)
    if getattr(ai, "sd_caption_model", None):
        openai_cfg.sd_caption_model = ai.sd_caption_model
    if getattr(ai, "sd_caption_system_prompt", None):
        openai_cfg.sd_caption_system_prompt = ai.sd_caption_system_prompt
    if getattr(ai, "sd_caption_role_prompt", None):
        openai_cfg.sd_caption_role_prompt = ai.sd_caption_role_prompt
    openai_cfg.vision_model_lifecycle = _map_lifecycle(getattr(ai, "vision_model_lifecycle", None), "vision")
    openai_cfg.caption_model_lifecycle = _map_lifecycle(getattr(ai, "caption_model_lifecycle", None), "caption")
    # PUB-041 vision cost optimization
    if getattr(ai, "vision_max_dimension", None) is not None:
        openai_cfg.vision_max_dimension = int(ai.vision_max_dimension)
    if getattr(ai, "vision_detail", None) is not None:
        openai_cfg.vision_detail = ai.vision_detail
    if getattr(ai, "vision_fallback_enabled", None) is not None:
        openai_cfg.vision_fallback_enabled = bool(ai.vision_fallback_enabled)
    if getattr(ai, "vision_fallback_max_dimension", None) is not None:
        openai_cfg.vision_fallback_max_dimension = int(ai.vision_fallback_max_dimension)
    if getattr(ai, "vision_fallback_detail", None) is not None:
        openai_cfg.vision_fallback_detail = ai.vision_fallback_detail


def emit_model_lifecycle_warnings(openai_cfg: OpenAIConfig) -> None:
    """Emit structured log warnings for model lifecycle advisories (PUB-040)."""
    for role, lc in [("vision", openai_cfg.vision_model_lifecycle), ("caption", openai_cfg.caption_model_lifecycle)]:
        if lc is None:
            continue
        level = _SEVERITY_TO_LEVEL.get(lc.severity, logging.WARNING)
        log_json(
            _source_logger,
            level,
            "model_lifecycle_warning",
            model_role=role,
            warning=lc.warning,
            shutdown_date=lc.shutdown_date,
            recommended_replacement=lc.recommended_replacement,
            severity=lc.severity,
        )


class ConfigSource(Protocol):
    """Interface every config backend implements, env-first or orchestrator-backed."""

    async def get_config(self, host: str) -> RuntimeConfig:
        """Return the runtime config bound to ``host``.

        Raises:
            TenantNotFoundError: If the host is unknown, malformed, or not bound to this app.
        """
        ...

    async def get_credentials(self, host: str, credentials_ref: str, *, tenant: str) -> dict[str, Any]:
        """Resolve an opaque credential ref into secret material for ``tenant``.

        ``tenant`` must be the authoritative tenant from the runtime response, not one
        derived from the Host header (#89).
        """
        ...

    def is_orchestrated(self) -> bool:
        """Return True when config comes from the orchestrator rather than the environment."""
        ...

    @property
    def orchestrator_client(self) -> OrchestratorClient | None:
        """Return the orchestrator HTTP client, or None in env-first mode."""
        ...


class EnvConfigSource:
    """Env-first config source (single-tenant).

    Host is accepted for request plumbing, but config comes from Feature 021 loader.
    Optional STANDALONE_HOST enforces a single-host allowlist for safety.
    """

    def __init__(self) -> None:
        """Load the application config once from CONFIG_PATH/ENV_PATH and latch STANDALONE_HOST."""
        self._standalone_host = os.environ.get("STANDALONE_HOST")

        config_path = os.environ.get("CONFIG_PATH")
        env_path = os.environ.get("ENV_PATH")
        self._cfg = load_application_config(config_path, env_path)

    def is_orchestrated(self) -> bool:
        """Return False: this source never talks to the orchestrator."""
        return False

    async def get_config(self, host: str) -> RuntimeConfig:
        """Return the single env-loaded config, labelled tenant ``default`` and no TTL.

        Raises:
            TenantNotFoundError: If STANDALONE_HOST is set and ``host`` does not match it.
        """
        h = normalize_host(host.strip())
        if self._standalone_host:
            allowed = normalize_host(self._standalone_host.strip())
            if h != allowed:
                raise TenantNotFoundError("Host not allowed in standalone mode")

        return RuntimeConfig(
            host=h,
            tenant="default",
            config=self._cfg,
            schema_version=None,
            config_version=None,
            ttl_seconds=None,
            credentials_refs=None,
        )

    @property
    def orchestrator_client(self) -> None:
        """Return None: env-first mode has no orchestrator client."""
        return None

    async def get_credentials(self, host: str, credentials_ref: str, *, tenant: str) -> dict[str, Any]:
        """Always raise: env-first deployments pass secrets as flat env vars, not refs.

        Raises:
            ConfigurationError: Always.
        """
        # Env-first mode does not support opaque refs; callers should use flat env vars.
        raise ConfigurationError("EnvConfigSource does not support credentials_ref resolution")


_LOCAL_HTTP_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def _check_orchestrator_base_url(base_url: str) -> None:
    """Require https, allowing plain http only on localhost, 127.0.0.1 or ::1.

    Raises:
        ConfigurationError: If the URL uses another scheme, has no host, or cannot be parsed.
    """
    try:
        parts = urlsplit(base_url)
        host = parts.hostname
    except ValueError:
        raise ConfigurationError("ORCHESTRATOR_BASE_URL is not a valid URL") from None
    scheme = parts.scheme.lower()
    if host and (scheme == "https" or (scheme == "http" and host in _LOCAL_HTTP_HOSTS)):
        return
    raise ConfigurationError(
        "ORCHESTRATOR_BASE_URL must use https (plain http is accepted only for localhost, 127.0.0.1 or ::1)"
    )


class OrchestratorConfigSource:
    """Orchestrator-backed config source (multi-tenant).

    Full implementation is added in Stories 02-05.
    """

    def __init__(self) -> None:
        """Read orchestrator endpoint, service token and cache tuning from the environment.

        Raises:
            ConfigurationError: If ORCHESTRATOR_BASE_URL or ORCHESTRATOR_SERVICE_TOKEN is missing.
        """
        self.base_url = os.environ.get("ORCHESTRATOR_BASE_URL")
        self.token = os.environ.get("ORCHESTRATOR_SERVICE_TOKEN")
        self.base_domain = os.environ.get("ORCHESTRATOR_BASE_DOMAIN") or "shibari.photo"

        if not self.base_url:
            raise ConfigurationError("ORCHESTRATOR_BASE_URL must be set for orchestrator config source")
        if not self.token:
            raise ConfigurationError("ORCHESTRATOR_SERVICE_TOKEN must be set when ORCHESTRATOR_BASE_URL is set")

        _check_orchestrator_base_url(self.base_url)

        max_runtime = int(os.environ.get("RUNTIME_CONFIG_CACHE_MAX_SIZE") or "1000")
        self._runtime_cache: RuntimeConfigCache[str, RuntimeConfig] = RuntimeConfigCache(max_size=max_runtime)
        self._negative_cache: RuntimeConfigCache[str, bool] = RuntimeConfigCache(max_size=NEGATIVE_CACHE_MAX_SIZE)

        max_cred = int(os.environ.get("CREDENTIAL_CACHE_MAX_SIZE") or "5000")
        self._cred_cache: CredentialCache[tuple[str, str, str], CredentialPayload] = CredentialCache(max_size=max_cred)
        self._cred_latest_version: dict[tuple[str, str], str] = {}
        self._single_flight = SingleFlight()

        self._cred_cache_enabled = (os.environ.get("CREDENTIAL_CACHE_ENABLED") or "true").lower() in (
            "1",
            "true",
            "yes",
            "on",
        )
        self._cred_cache_ttl_seconds = int(os.environ.get("CREDENTIAL_CACHE_TTL_SECONDS") or "600")

        self._client = OrchestratorClient(
            base_url=self.base_url,
            service_token=self.token,
            prefer_post=prefer_post_default(),
        )

    @property
    def orchestrator_client(self) -> OrchestratorClient:
        """Return the shared orchestrator HTTP client used for runtime and credential calls."""
        return self._client

    def is_orchestrated(self) -> bool:
        """Return True: config is fetched per host from the orchestrator."""
        return True

    async def get_config(self, host: str) -> RuntimeConfig:
        """Fetch (or serve from cache) the runtime config for ``host``.

        A fresh cache entry is returned directly. While the orchestrator is unavailable, an
        expired entry is served for at most ``STALE_MAX_AGE_SECONDS`` past its expiry (each serve
        logs ``runtime_config_stale_served``), so a brief outage does not take the data plane down.
        A host the orchestrator reports as unknown or not bound loses its cached entry, and other
        fetch failures are never answered from the cache. Model lifecycle warnings are emitted
        only on a fresh fetch.

        Raises:
            TenantNotFoundError: Host is malformed, unknown, or not bound to publisher_v2.
            UnsupportedSchemaError: Orchestrator answered with runtime schema older than v2.
            OrchestratorUnavailableError: Fetch failed and no cached config may be served.
        """
        if not validate_host(host):
            raise TenantNotFoundError("Invalid host shape")
        h = normalize_host(host.strip())

        cached, fresh = self._runtime_cache.get(h)
        if cached and fresh:
            return cached

        # Known-unknown host (see NEGATIVE_CACHE_TTL_SECONDS): answer without asking the orchestrator.
        _, negative_fresh = self._negative_cache.get(h)
        if negative_fresh:
            raise TenantNotFoundError("Host is not a known publisher_v2 tenant")

        request_id = current_correlation_id() or str(uuid.uuid4())
        try:
            payload = await self._client.get_runtime_by_host(h, request_id=request_id)
            runtime = OrchestratorRuntimeResponse.model_validate(payload)
            if runtime.app_type != "publisher_v2":
                raise TenantNotFoundError("Host is not bound to publisher_v2")

            # #97 stage 4: orchestrator schema v1 support removed — v2 only.
            schema_version = int(runtime.schema_version or 1)
            if schema_version < 2:
                raise UnsupportedSchemaError(
                    f"Orchestrator runtime schema v{schema_version} is no longer supported (#97 stage 4); "
                    "upgrade the orchestrator to schema v2"
                )
            cfg_v2 = OrchestratorConfigV2.model_validate(runtime.config)
            app_cfg, creds = await self._build_app_config_v2(h, runtime.tenant, cfg_v2)

            # PUB-040: Emit lifecycle warnings on fresh fetch (not on cache hit)
            emit_model_lifecycle_warnings(app_cfg.openai)

            rc = RuntimeConfig(
                host=h,
                tenant=runtime.tenant,
                config=app_cfg,
                schema_version=schema_version,
                config_version=runtime.config_version,
                ttl_seconds=runtime.ttl_seconds,
                credentials_refs=creds,
            )

            self._runtime_cache.set(h, rc, ttl_seconds=runtime.ttl_seconds)
            return rc
        except TenantNotFoundError:
            # Unknown (404) or unbound host: drop any cached config so it is never served again, and
            # remember the host briefly; transient errors are never cached.
            self._runtime_cache.delete(h)
            self._negative_cache.set(h, True, ttl_seconds=NEGATIVE_CACHE_TTL_SECONDS)
            raise
        except UnsupportedSchemaError:
            # Permanent misconfiguration — surface as-is rather than masking it
            # as transient unavailability.
            raise
        except OrchestratorUnavailableError:
            # Serve the cached config for a bounded time past its freshness expiry.
            stale = self._stale_within_limit(h, cached, fresh)
            if stale is not None:
                return stale
            raise
        except Exception as exc:
            # Parse, validation and configuration failures are never answered from the cache.
            log_json(_source_logger, logging.ERROR, "runtime_config_load_failed", host=h, error=describe_error(exc))
            raise OrchestratorUnavailableError("Failed to load runtime config") from exc

    def _stale_within_limit(self, host: str, cached: RuntimeConfig | None, fresh: bool) -> RuntimeConfig | None:
        """Return the cached config when it is at most ``STALE_MAX_AGE_SECONDS`` past expiry, else None."""
        if cached is None or fresh:
            return None
        expires_at = self._runtime_cache.expires_at(host)
        if expires_at is None:
            return None
        age = time.time() - expires_at
        if age > STALE_MAX_AGE_SECONDS:
            return None
        self._runtime_cache.mark_stale_served()
        log_json(
            _source_logger,
            logging.WARNING,
            "runtime_config_stale_served",
            host=host,
            stale_age_seconds=int(age),
        )
        return cached

    async def get_credentials(self, host: str, credentials_ref: str, *, tenant: str) -> dict[str, Any]:
        """Resolve an opaque credential ref for the AUTHORITATIVE tenant (#89).

        ``tenant`` must come from the orchestrator runtime response — never
        derive it from the Host header: for custom domains the first DNS
        label is attacker-adjacent and collapses distinct tenants.
        """
        if not validate_host(host):
            raise TenantNotFoundError("Invalid host shape")
        if not tenant or not tenant.strip():
            raise CredentialResolutionError("Missing authoritative tenant for credential resolution")
        tenant = tenant.strip()

        async def _resolve() -> CredentialPayload:
            request_id = current_correlation_id() or str(uuid.uuid4())
            data = await self._client.resolve_credentials(tenant, credentials_ref, request_id=request_id)
            provider = str(data.get("provider") or "")
            if provider == "dropbox":
                return DropboxCredentials.model_validate(data)
            if provider == "openai":
                return OpenAICredentials.model_validate(data)
            if provider == "telegram":
                return TelegramCredentials.model_validate(data)
            if provider == "smtp":
                return SMTPCredentials.model_validate(data)
            if provider == "managed":
                return ManagedStorageCredentials.model_validate(data)
            raise CredentialResolutionError(f"Unsupported provider: {provider}")

        # Single-flight key should not include version (unknown until resolved)
        sf_key = f"{tenant}:{credentials_ref}"

        if self._cred_cache_enabled:
            latest_version = self._cred_latest_version.get((tenant, credentials_ref))
            if latest_version:
                cached = self._cred_cache.get((tenant, credentials_ref, latest_version))
                if cached is not None:
                    return cast(dict[str, Any], cached.model_dump())

        payload: CredentialPayload = await self._single_flight.do(sf_key, _resolve)

        if self._cred_cache_enabled:
            self._cred_latest_version[(tenant, credentials_ref)] = payload.version
            self._cred_cache.set(
                (tenant, credentials_ref, payload.version),
                payload,
                ttl_seconds=self._cred_cache_ttl_seconds,
            )

        return cast(dict[str, Any], payload.model_dump())

    def check_connectivity_host(self) -> str:
        """Return a valid host used for readiness connectivity checks."""
        bd = (self.base_domain or "shibari.photo").lstrip(".")
        return f"healthcheck.{bd}"

    async def check_connectivity(self) -> None:
        """Probe the orchestrator for readiness, raising if it cannot be reached.

        A 404 (TenantNotFoundError) for the synthetic healthcheck host counts as success:
        it proves connectivity and authentication without depending on a real tenant.
        """
        host = self.check_connectivity_host()
        request_id = current_correlation_id() or str(uuid.uuid4())
        try:
            await self._client.get_runtime_by_host(host, request_id=request_id)
        except TenantNotFoundError:
            return

    def _resolve_path(self, root: str, value: str | None, default_suffix: str) -> str:
        """Join ``root`` with a relative segment, or accept an already-rooted S3 key prefix.

        Orchestrator commonly sends full bucket-relative paths for ``archive``/``keep``/``remove``
        (e.g. ``tenant/root/archive``). Those must not be prefixed with ``root`` again.
        """
        r = root.strip().rstrip("/")
        if value is None or not str(value).strip():
            candidate = f"{r}/{default_suffix.lstrip('/')}"
        else:
            s = str(value).strip()
            candidate = s if s.startswith("/") or (r and (s == r or s.startswith(f"{r}/"))) else f"{r}/{s.lstrip('/')}"
        if ".." in candidate.split("/"):
            raise ConfigurationError("Storage path contains '..' which is not allowed")
        return candidate

    async def _build_app_config_v2(
        self, host: str, tenant: str, cfg: OrchestratorConfigV2
    ) -> tuple[ApplicationConfig, dict[str, str]]:
        """Schema v2: parse additional blocks and maintain forward-compatibility."""
        features = FeaturesConfig(**feature_kwargs(cfg.features))

        storage = cfg.storage
        if storage.provider not in ("dropbox", "managed"):
            raise ConfigurationError(f"Unsupported storage provider: {storage.provider}")

        root = storage.paths.root
        archive = self._resolve_path(root, storage.paths.archive, "archive")
        keep = self._resolve_path(root, storage.paths.keep, "keep")
        remove = self._resolve_path(root, storage.paths.remove, "reject")

        storage_paths = StoragePathConfig(
            image_folder=root, archive_folder=archive, folder_keep=keep, folder_remove=remove
        )

        creds_refs: dict[str, str] = {"storage": storage.credentials_ref}
        dropbox_cfg: DropboxConfig | None = None
        managed_cfg: ManagedStorageConfig | None = None

        if storage.provider == "managed":
            data = await self.get_credentials(host, storage.credentials_ref, tenant=tenant)
            ms_creds = ManagedStorageCredentials.model_validate(data)
            managed_cfg = ManagedStorageConfig(
                access_key_id=ms_creds.access_key_id,
                secret_access_key=ms_creds.secret_access_key,
                endpoint_url=ms_creds.endpoint_url,
                bucket=ms_creds.bucket,
                region=ms_creds.region,
            )
        else:
            data = await self.get_credentials(host, storage.credentials_ref, tenant=tenant)
            db_creds = DropboxCredentials.model_validate(data)
            dropbox_cfg = DropboxConfig(
                app_key=os.environ["DROPBOX_APP_KEY"],
                app_secret=os.environ["DROPBOX_APP_SECRET"],
                refresh_token=db_creds.refresh_token,
                image_folder=root,
                archive_folder=archive,
                folder_keep=keep,
                folder_remove=remove,
            )

        # Publishers: only enabled entries should be considered
        enabled_pubs = [p for p in cfg.publishers if p.enabled]
        telegram_cfg: TelegramConfig | None = None
        email_cfg: EmailConfig | None = None

        telegram_enabled = False
        email_enabled = False

        for p in enabled_pubs:
            if p.type == "telegram" and not telegram_cfg:
                channel_id = str(p.config.get("channel_id") or "").strip()
                if channel_id:
                    telegram_enabled = True
                    telegram_cfg = TelegramConfig(bot_token=None, channel_id=channel_id)
                    if p.credentials_ref:
                        creds_refs["telegram"] = p.credentials_ref
            # FetLife / generic email use shared email_server.password_ref
            if p.type in ("fetlife", "email") and not email_cfg and cfg.email_server and cfg.email_server.password_ref:
                recipient = str(p.config.get("recipient") or "").strip()
                if recipient and cfg.email_server.from_email:
                    email_enabled = True
                    conf = cfg.confirmation
                    email_cfg = EmailConfig(
                        sender=cfg.email_server.from_email,
                        recipient=recipient,
                        password=None,
                        smtp_server=cfg.email_server.host,
                        smtp_port=int(cfg.email_server.port),
                        use_tls=bool(cfg.email_server.use_tls),
                        smtp_username=cfg.email_server.username,
                        confirmation_to_sender=bool(conf.confirmation_to_sender)
                        if conf is not None and conf.confirmation_to_sender is not None
                        else True,
                        confirmation_tags_count=int(conf.confirmation_tags_count)
                        if conf is not None and conf.confirmation_tags_count is not None
                        else 5,
                        confirmation_tags_nature=str(conf.confirmation_tags_nature)
                        if conf is not None and conf.confirmation_tags_nature is not None
                        else "short, lowercase, human-friendly topical nouns; no hashtags; no emojis",
                        caption_target=str(p.config.get("caption_target") or "subject"),
                        subject_mode=str(p.config.get("subject_mode") or "normal"),
                    )
                    creds_refs["smtp"] = cfg.email_server.password_ref

        platforms = PlatformsConfig(
            telegram_enabled=telegram_enabled,
            email_enabled=email_enabled,
        )

        # AI settings (non-secret). If missing, force-disable AI feature.
        openai_cfg = OpenAIConfig()
        if cfg.ai and cfg.ai.credentials_ref:
            creds_refs["openai"] = cfg.ai.credentials_ref
            apply_orchestrator_ai_to_openai_cfg(cfg.ai, openai_cfg)
        else:
            features.analyze_caption_enabled = False

        cf = cfg.captionfile
        captionfile = CaptionFileConfig(
            extended_metadata_enabled=bool(cf.extended_metadata_enabled)
            if cf and cf.extended_metadata_enabled is not None
            else False,
            artist_alias=cf.artist_alias if cf else None,
        )

        ct = cfg.content
        content = ContentConfig(
            hashtag_string=ct.hashtag_string or "" if ct else "",
            archive=bool(ct.archive) if ct and ct.archive is not None else True,
            debug=bool(ct.debug) if ct and ct.debug is not None else False,
            voice_profile=ct.voice_profile if ct else None,
            voice_profile_tags=ct.voice_profile_tags if ct else None,
        )

        # #97 stage 1: library flag resolved centrally (env override, else managed presence)
        features.library_enabled = resolve_library_enabled_env(managed_cfg is not None)

        web_cfg, auth0_cfg = load_web_and_auth0_from_env()
        auth0_cfg = _apply_orchestrator_auth_policy(auth0_cfg, cfg)
        app_cfg = ApplicationConfig(
            dropbox=dropbox_cfg,
            managed=managed_cfg,
            storage_paths=storage_paths,
            openai=openai_cfg,
            platforms=platforms,
            features=features,
            telegram=telegram_cfg,
            email=email_cfg,
            content=content,
            captionfile=captionfile,
            web=web_cfg,
            auth0=auth0_cfg,
        )
        return app_cfg, creds_refs


def _apply_orchestrator_auth_policy(auth0_cfg: Auth0Config | None, cfg: OrchestratorConfigV2) -> Auth0Config | None:
    """Apply the tenant's orchestrator `auth` block on top of the env Auth0 config.

    In orchestrator mode, tenant runtime config may include an `auth` block. We use it to:
    - Enable/disable Auth0 login per tenant (`auth.enabled`)
    - Override the per-tenant admin allowlist (`auth.allowed_emails`)

    Auth0 OAuth client credentials remain global (env-based) in Publisher.

    Returns:
        The adjusted config, or None when the tenant disables auth. With no `auth` block the
        env-derived config is returned unchanged.

    Raises:
        ConfigurationError: Tenant enables auth but the dyno has no Auth0 env config.
    """
    auth = getattr(cfg, "auth", None)
    if auth is None:
        # No auth policy provided by orchestrator; keep env behavior.
        return auth0_cfg

    if not bool(getattr(auth, "enabled", False)):
        # Explicitly disabled for this tenant.
        return None

    if auth0_cfg is None:
        # Tenant wants auth enabled but dyno has no Auth0 app config.
        raise ConfigurationError("Auth0 must be configured in env when orchestrator auth.enabled=true")

    allowed = [str(e).strip() for e in (getattr(auth, "allowed_emails", None) or []) if str(e).strip()]
    # Override allowlist (can be empty to effectively deny all).
    return auth0_cfg.model_copy(update={"admin_emails": ",".join(allowed)})


@lru_cache(maxsize=1)
def get_config_source() -> ConfigSource:
    """Factory for config sources.

    - If CONFIG_SOURCE=env: force env-first.
    - Else if ORCHESTRATOR_BASE_URL set: orchestrator mode.
    - Else: env-first.
    """
    override = (os.environ.get("CONFIG_SOURCE") or "").strip().lower()
    if override == "env":
        return EnvConfigSource()

    if os.environ.get("ORCHESTRATOR_BASE_URL"):
        return OrchestratorConfigSource()

    return EnvConfigSource()


def clear_config_source_cache() -> None:
    """Test helper."""
    get_config_source.cache_clear()
