"""CLI entrypoint: builds the services, runs one workflow, and maps the result to an exit code."""

import argparse
import asyncio
import logging
import sys
from datetime import UTC, datetime

from publisher_v2.config.loader import load_application_config
from publisher_v2.config.runtime_settings import load_runtime_settings
from publisher_v2.core.exceptions import StorageError
from publisher_v2.core.workflow import NO_VALID_CAPTION, NOTHING_LEFT, WorkflowOrchestrator
from publisher_v2.services.ai import AIService, CaptionGeneratorOpenAI, VisionAnalyzerOpenAI
from publisher_v2.services.publishers import build_publishers
from publisher_v2.services.storage_factory import create_storage
from publisher_v2.utils import preview as preview_utils
from publisher_v2.utils.captions import build_metadata_phase1, build_metadata_phase2, format_caption, normalize_tags
from publisher_v2.utils.logging import describe_error, log_json, setup_logging


def parse_args() -> argparse.Namespace:
    """Parse the publisher CLI arguments.

    ``--config`` is still accepted so existing invocations keep working, but the
    value is ignored: INI support was removed in #97 stage 4 and configuration
    comes from the environment.
    """
    parser = argparse.ArgumentParser(description="Social Media Publisher V2")
    parser.add_argument(
        "--config",
        required=False,
        default=None,
        help="Deprecated (#97 stage 4): INI support removed; the file is ignored. Configure via env vars.",
    )
    parser.add_argument("--env", required=False, help="Optional path to .env file")
    parser.add_argument("--debug", action="store_true", help="Override debug mode to True")
    parser.add_argument("--select", required=False, help="Select a specific filename to post")
    parser.add_argument(
        "--dry-publish",
        action="store_true",
        help="Run full pipeline but skip actual platform publishing and archive",
    )
    parser.add_argument(
        "--preview",
        action="store_true",
        help="Preview mode: show what will be published without taking any actions (human-readable output)",
    )
    parser.add_argument(
        "--tenant",
        required=False,
        default=None,
        help=(
            "Tenant whose caption history and publish records this run reads and writes (default: 'default'). "
            "Required when the database holds rows for other tenants."
        ),
    )
    return parser.parse_args()


async def main_async() -> int:
    """Run one publish (or preview) cycle end to end and return the process exit code.

    Preview mode implies ``--dry-publish``, drops logging to WARNING so the
    human-readable report is not buried in JSON logs, and must not publish,
    archive or mutate state.

    Returns:
        0 on success, 1 when the workflow failed or storage raised a
        ``StorageError`` (#88: reported as one line, not a traceback), 2 when
        the database holds other tenants' rows and no (or a blank) ``--tenant``
        was given, or when that check cannot query the database, 3 when an
        automatic run has nothing left to publish (a preview then returns 1).

    Raises:
        ConfigurationError: The configuration is invalid, or orchestrated mode has no database.
    """
    args = parse_args()

    # Preview mode uses minimal logging (suppress JSON logs)
    if args.preview:
        setup_logging(logging.WARNING)
    else:
        setup_logging(logging.INFO)

    logger = logging.getLogger("publisher_v2")

    # #143: runtime tunables are parsed once per process and injected below.
    settings = load_runtime_settings()

    cfg = load_application_config(args.config, args.env)
    if args.debug:
        cfg.content.debug = True

    # A blank or whitespace-only --tenant counts as not given.
    requested_tenant = (args.tenant or "").strip() or None
    tenant = requested_tenant or "default"

    # Optional: caption history DB for anti-repetition
    caption_store = None
    publish_store = None
    caption_draft_store = None
    image_catalog_store = None
    from publisher_v2.db import has_other_tenant_rows, init_db, is_db_available, require_database
    from publisher_v2.db.caption_draft_store import CaptionDraftStore
    from publisher_v2.db.caption_store import CaptionStore
    from publisher_v2.db.image_catalog_store import ImageCatalogStore
    from publisher_v2.db.publish_store import PublishStore

    # After the configuration, which reads the environment file; before any storage, AI or publish call.
    require_database(settings)
    if is_db_available():
        sf = init_db(settings)
        # A database shared with other tenants needs an explicit tenant; checked before any side effect.
        if sf is not None and requested_tenant is None:
            try:
                shared = await has_other_tenant_rows(sf, tenant)
            except Exception as exc:
                log_json(logger, logging.ERROR, "cli_tenant_check_failed", error=describe_error(exc))
                print("Error: the database could not be checked for other tenants.", file=sys.stderr)
                return 2
        else:
            shared = False
        if shared:
            message = "The database holds rows for other tenants; pass --tenant to choose the tenant for this run."
            log_json(logger, logging.ERROR, "cli_tenant_required", option="--tenant")
            print(f"Error: {message}", file=sys.stderr)
            return 2
        if sf is not None:
            caption_store = CaptionStore(sf, settings=settings)
            publish_store = PublishStore(sf, lease_ttl_seconds=settings.publish_lease_ttl_seconds)
            caption_draft_store = CaptionDraftStore(sf, settings=settings)
            image_catalog_store = ImageCatalogStore(sf)
            log_json(logger, logging.INFO, "caption_history_db_enabled")

    storage = create_storage(cfg, settings=settings)
    analyzer = VisionAnalyzerOpenAI(cfg.openai)
    generator = CaptionGeneratorOpenAI(cfg.openai)
    ai_service = AIService(analyzer, generator, settings=settings)

    log_json(
        logger,
        logging.INFO,
        "feature_toggles_loaded",
        analyze_caption_enabled=cfg.features.analyze_caption_enabled,
        publish_enabled=cfg.features.publish_enabled,
    )

    publishers = build_publishers(cfg)

    # Preview mode: show header
    if args.preview:
        preview_utils.print_preview_header()
        preview_utils.print_config_summary(
            vision_model=cfg.openai.vision_model,
            caption_model=cfg.openai.caption_model,
            config_file=args.config,
        )
        print(f"  Feature - Analyze & Caption: {'ON' if cfg.features.analyze_caption_enabled else 'OFF'}")
        print(f"  Feature - Publish: {'ON' if cfg.features.publish_enabled else 'OFF'}")

    orchestrator = WorkflowOrchestrator(
        cfg,
        storage,
        ai_service,
        publishers,
        caption_store=caption_store,
        publish_store=publish_store,
        caption_draft_store=caption_draft_store,
        image_catalog_store=image_catalog_store,
        tenant=tenant,
        settings=settings,
    )

    # Execute workflow (preview implies dry_publish)
    try:
        result = await orchestrator.execute(
            select_filename=args.select, dry_publish=args.dry_publish or args.preview, preview_mode=args.preview
        )
    except StorageError as exc:
        # #88: storage failures (e.g. expired refresh token) exit with a
        # one-line message instead of an unhandled traceback.
        log_json(logger, logging.ERROR, "storage_error", error=describe_error(exc))
        if args.preview:
            preview_utils.print_error(str(exc))
        return 1
    finally:
        # #84: close the OpenAI HTTP clients at CLI exit.
        await ai_service.aclose()

    # Preview mode: show results
    if args.preview:
        if not result.success:
            preview_utils.print_error(result.error or "Unknown error")
            return 1

        # Show image details
        preview_utils.print_image_details(
            filename=result.image_name,
            folder=result.image_folder or cfg.storage_paths.image_folder,
            sha256=result.sha256 or "unknown",
            dropbox_url=result.source_url or "unknown",
            is_new=True,
        )
        pick_reason = getattr(result, "pick_reason", None)
        if isinstance(pick_reason, str) and pick_reason:
            preview_utils.print_pick_reason(pick_reason)

        # Show vision analysis (always call to show disabled state)
        preview_utils.print_vision_analysis(
            analysis=result.image_analysis,
            model=analyzer.model,
            feature_enabled=cfg.features.analyze_caption_enabled,
        )

        # Show caption
        if result.caption_spec:
            hashtag_count = result.caption.count("#")
            preview_utils.print_caption(
                caption=result.caption,
                spec=result.caption_spec,
                model=generator.model,
                hashtag_count=hashtag_count,
                feature_enabled=cfg.features.analyze_caption_enabled,
            )
            # Show caption sidecar content (sd_caption + metadata)
            if result.image_analysis and getattr(result.image_analysis, "sd_caption", None):
                created_iso = datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
                # PUB-051: same rule as the workflow's ``sd_from_vision``. The multi-platform
                # generator returns no sd_caption, so with SD prompts enabled the analysis's
                # sd_caption came from the vision call and the sidecar names its model.
                sd_from_vision = (
                    bool(getattr(cfg.openai, "sd_caption_enabled", False))
                    and hasattr(ai_service, "create_multi_caption_pair_from_analysis")
                    and hasattr(generator, "generate_multi")
                )
                if sd_from_vision:
                    model_version = getattr(analyzer, "model", None) or ""
                else:
                    model_version = getattr(generator, "sd_caption_model", None) or getattr(generator, "model", "")
                file_meta = await storage.get_file_metadata(cfg.storage_paths.image_folder, result.image_name)
                phase1 = build_metadata_phase1(
                    image_file=result.image_name,
                    sha256=result.sha256 or "",
                    created_iso=created_iso,
                    sd_caption_version="v1.0",
                    model_version=str(model_version),
                    dropbox_file_id=file_meta.file_id,
                    dropbox_rev=file_meta.revision,
                    artist_alias=cfg.captionfile.artist_alias,
                )
                meta = dict(phase1)
                if cfg.captionfile.extended_metadata_enabled:
                    meta.update(build_metadata_phase2(result.image_analysis))
                sd_caption_text = result.image_analysis.sd_caption or ""
                preview_utils.print_caption_sidecar_preview(sd_caption_text, meta)

        # Show platform preview with per-platform AI-generated captions (AC18)
        platform_captions = {}
        for pub in publishers:
            if pub.is_enabled():
                # Use AI-generated per-platform caption if available, else fall back to generic
                raw_caption = result.platform_captions.get(pub.platform_name, result.caption)
                outcome = result.publish_results.get(pub.platform_name)
                if outcome is not None and outcome.error == NO_VALID_CAPTION:
                    raw_caption = ""  # nothing would be sent; do not show another platform's text
                platform_captions[pub.platform_name] = format_caption(
                    pub.platform_name,
                    raw_caption,
                    smart_hashtags=cfg.features.smart_hashtags_enabled,
                )

        # Compute email subject preview if email is enabled
        email_subject = None
        email_caption_target = None
        email_subject_mode = None
        if cfg.platforms.email_enabled and cfg.email:
            email_caption_formatted = platform_captions.get("email", result.caption)
            # Build subject similar to EmailPublisher
            prefix_map = {"normal": "", "private": "Private: ", "avatar": "Avatar: "}
            email_subject_mode = (cfg.email.subject_mode or "normal").lower()
            prefix = prefix_map.get(email_subject_mode, "")
            email_caption_target = (cfg.email.caption_target or "subject").lower()
            if email_caption_target == "subject" or email_caption_target == "both":
                email_subject = f"{prefix}{email_caption_formatted}"
            else:
                email_subject = f"{prefix}Photo upload"

        preview_utils.print_platform_preview(
            publishers=publishers,
            caption=result.caption,
            platform_captions=platform_captions,
            email_subject=email_subject,
            email_caption_target=email_caption_target,
            email_subject_mode=email_subject_mode,
            publish_enabled=cfg.features.publish_enabled,
        )

        # Show email confirmation details (FetLife email path)
        if cfg.platforms.email_enabled and cfg.email:
            tags_sample = None
            if result.image_analysis:
                tags_sample = normalize_tags(
                    result.image_analysis.tags or [],
                    cfg.email.confirmation_tags_count,
                )
            auth0_cfg = getattr(cfg, "auth0", None)
            admin_rcpt = list(auth0_cfg.admin_emails_list) if auth0_cfg is not None else []
            preview_utils.print_email_confirmation_preview(
                enabled=True,
                to_sender=cfg.email.confirmation_to_sender,
                tags_count=cfg.email.confirmation_tags_count,
                tags_sample=tags_sample,
                nature=cfg.email.confirmation_tags_nature,
                confirmation_recipients=admin_rcpt or None,
                confirmation_fallback_email=str(getattr(cfg.email, "sender", "") or ""),
            )

        # Show footer
        preview_utils.print_preview_footer()
        return 0

    # Normal mode: JSON logging
    log_json(
        logger,
        logging.INFO,
        "workflow_complete",
        success=result.success,
        outcome=result.outcome,
        image=result.image_name,
        archived=result.archived,
        correlation_id=result.correlation_id,
        results={k: {"success": v.success, "post_id": v.post_id} for k, v in result.publish_results.items()},
    )
    if result.outcome == NOTHING_LEFT:
        return 3
    return 0 if result.success else 1


def main() -> None:
    """Run :func:`main_async` on a fresh event loop and exit with its return code."""
    raise SystemExit(asyncio.run(main_async()))


if __name__ == "__main__":
    main()
