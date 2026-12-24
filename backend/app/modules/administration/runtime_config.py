"""Runtime overlay for all configurable settings.

Writes overrides to the shared ``_overlay`` dict (defined in ``app.core.config``)
instead of mutating the ``settings`` singleton. The ``ConfigResolver`` reads
``_overlay`` on every attribute access, so all 16+ call sites see the effective
value without code changes. See ADR-0002.
"""

from __future__ import annotations

import json
import secrets
from pathlib import Path
from typing import Any, Optional

from printstash_core.mesh.preview_profile import ThumbnailSupersample
from sqlalchemy import func
from sqlmodel import Session, col, select

from app.core.config import (
    DEFAULT_JWT_SECRET,
    _overlay,
    _overlay_lock,
    ensure_dirs,
    settings,
)
from app.core.logging import get_logger
from app.core.time import utcnow
from app.db.models import File, LibraryRevision, SystemConfig
from app.modules.administration import withheld_secrets as withheld
from app.modules.storage.storage_providers import (
    SFTPProviderConfig,
    StorageProviderConfig,
    merge_provider_secrets,
    parse_provider_config,
    provider_transport,
    resolve_transport,
    sanitized_provider_config,
    split_provider_config,
)
from app.runtime.maintenance import guarded_storage_configuration
from app.schemas.editing import EditingBase
from app.schemas.production_costing import PricingRates

from .config_repository import get_or_create, is_configured

logger = get_logger(__name__)

# Sentinel for "argument not provided" so callers can leave a field untouched
# while still being allowed to pass an explicit ``None`` to clear it.
_UNSET: Any = object()

# v0.12's compatibility S3 adapter used this literal namespace. Keep it
# independent from the process environment so legacy rows are never
# reinterpreted after an operator changes VAULT_S3_ROOT.
LEGACY_S3_ROOT = "vault-data"


def get_config(session: Session) -> SystemConfig:
    return get_or_create(session)


def ensure_storage_identity(session: Session) -> str:
    """Create the random installation identity before storage is composed."""
    config = get_or_create(session)
    if not config.storage_identity:
        # 256 bits gives the installation binding enough entropy that a copied
        # sentinel cannot plausibly collide with another vault.
        config.storage_identity = secrets.token_hex(32)
        config.updated_at = utcnow()
        session.add(config)
        session.commit()
    _overlay["storage_identity"] = config.storage_identity
    return config.storage_identity


def ensure_legacy_s3_root(session: Session) -> bool:
    """Pin the historical S3 root for an untyped legacy configuration.

    The migration normally performs this backfill. The startup repair is kept
    as a compatibility net for databases that were stamped or created outside
    the normal migration path. Recovery-only startup does not call this mutating
    repair; ``_merge_config_overlay`` still projects the literal in memory.
    """
    config = session.get(SystemConfig, 1)
    if (
        config is None
        or config.storage_provider
        or config.storage_backend != "s3"
        or config.s3_root
    ):
        return False
    config.s3_root = LEGACY_S3_ROOT
    config.updated_at = utcnow()
    session.add(config)
    session.commit()
    session.refresh(config)
    return True


def enroll_legacy_local_roots(session: Session) -> dict[str, bool]:
    """Safely bind markerless v0.12 local roots during startup.

    A markerless non-empty root is enrolled only when DB-referenced managed
    files still match their recorded size and hash. A genuinely new,
    unconfigured installation leaves even empty roots untouched: first-run
    setup is the only flow allowed to claim them. All other roots remain
    read-only until an explicit enrollment flow proves them.
    """
    from app.modules.storage.storage_backend.local import enroll_legacy_local_root

    if settings.storage_backend != "local":
        return {"data": True, "thumb": True}
    identity = str(_overlay.get("storage_identity") or "")
    # A startup probe must remain bounded.  Hashing every historical row here
    # turns a missing sentinel into an unbounded migration and can keep a large
    # installation in recovery for hours.  The oldest deterministic sample is
    # enough to prove that this is the configured legacy tree; all remaining
    # rows are still reconciled by the normal scanner after enrollment.
    managed_rows_exist = (
        session.exec(
            select(File.id)
            .where(File.is_external == False)  # noqa: E712
            .limit(1)
        ).first()
        is not None
    )
    candidate_files = session.exec(
        select(File)
        .where(File.is_external == False)  # noqa: E712
        .where(File.sha256.is_not(None))
        .where(func.length(File.sha256) == 64)
        .order_by(File.id)  # pyright: ignore[reportArgumentType]
        .limit(32)
    ).all()
    files = [
        file
        for file in candidate_files
        if isinstance(file.sha256, str)
        and len(file.sha256) == 64
        and all(char in "0123456789abcdefABCDEF" for char in file.sha256)
    ][:3]
    fresh_install = not is_configured(session) and not managed_rows_exist
    if fresh_install:
        # Startup is unauthenticated and must not mutate a candidate mount.
        # Besides preserving that ownership boundary, leaving the roots truly
        # empty lets /setup validate them before it writes their binding.
        return {"data": False, "thumb": False}

    data_proofs: list[tuple[Path, int, str | None]] = [
        (Path(file.path), file.size_bytes, file.sha256) for file in files if file.path
    ]
    data_root = Path(settings.data_dir)
    thumb_root = Path(settings.thumb_dir)
    data_enrolled = enroll_legacy_local_root(
        data_root,
        role="data",
        installation=identity,
        proofs=data_proofs,
    )

    # Thumbnail rows historically carried no content hash. A same-size file at
    # a markerless, separately-mounted thumb path is therefore not evidence of
    # the right installation and must await explicit administrator enrollment.
    # The only safe automatic exception is a thumb root physically co-located
    # under the already-proven data root.
    try:
        thumb_is_co_located = thumb_root.resolve(strict=False).is_relative_to(
            data_root.resolve(strict=False)
        )
    except OSError:
        thumb_is_co_located = False
    thumb_proofs: list[tuple[Path, int, str | None]] = []
    if data_enrolled and thumb_is_co_located:
        for file in files:
            if not file.thumbnail_path:
                continue
            path = Path(file.thumbnail_path)
            try:
                thumb_proofs.append((path, path.stat().st_size, None))
            except OSError:
                return {"data": data_enrolled, "thumb": False}
    thumb_enrolled = enroll_legacy_local_root(
        thumb_root,
        role="thumb",
        installation=identity,
        proofs=thumb_proofs,
        allow_size_only=thumb_is_co_located and data_enrolled,
    )
    return {"data": data_enrolled, "thumb": thumb_enrolled}


def _merge_config_overlay(config: SystemConfig) -> None:
    def _set(key: str, value) -> None:
        if value is not None and value != "":
            _overlay[key] = value

    if config.storage_provider and config.storage_provider_config_json:
        provider = _stored_provider_config(config)
        if provider is not None:
            _project_provider_overlay(provider)
        else:
            _overlay["storage_provider_error"] = _STORED_PROVIDER_INVALID
    if config.storage_identity:
        _overlay["storage_identity"] = config.storage_identity
    if config.data_dir and not config.storage_provider:
        _overlay["data_dir"] = Path(config.data_dir)
    if config.thumb_dir and not config.storage_provider:
        _overlay["thumb_dir"] = Path(config.thumb_dir)
    if not config.storage_provider:
        if config.storage_backend:
            # An explicit legacy DB backend outranks the new provider env input.
            # The empty overlay value intentionally shadows the frozen env value.
            _overlay["storage_provider"] = ""
        _set("storage_backend", config.storage_backend)
        _set("s3_bucket", config.s3_bucket)
        _set("s3_endpoint_url", config.s3_endpoint_url)
        _set("s3_region", config.s3_region)
        _set("s3_access_key", config.s3_access_key)
        _set("s3_secret_key", config.s3_secret_key)
        if withheld.vault_is_s3(config) and withheld.applies(withheld.VAULT_S3, config):
            _overlay["storage_provider_error"] = _CREDENTIALS_WITHHELD
        if config.storage_backend == "s3":
            # Recovery-only startup deliberately does not persist repairs, but
            # must still use the historical root rather than ambient env.
            _overlay["s3_root"] = config.s3_root or LEGACY_S3_ROOT
    if config.backup_retention_days is not None:
        _overlay["backup_retention_days"] = config.backup_retention_days
    if config.storage_min_free_bytes is not None:
        _overlay["storage_min_free_bytes"] = config.storage_min_free_bytes
    if config.trash_retention_days is not None:
        _overlay["trash_retention_days"] = config.trash_retention_days
    if config.model_thumbnail_width is not None:
        _overlay["model_thumbnail_width"] = config.model_thumbnail_width
    if config.model_thumbnail_supersample is not None:
        _overlay["model_thumbnail_supersample"] = config.model_thumbnail_supersample
    _set("backup_s3_bucket", config.backup_s3_bucket)
    _set("backup_s3_endpoint_url", config.backup_s3_endpoint_url)
    _set("backup_s3_region", config.backup_s3_region)
    _set("backup_s3_access_key", config.backup_s3_access_key)
    _set("backup_s3_secret_key", config.backup_s3_secret_key)
    if config.oidc_enabled is not None:
        _overlay["oidc_enabled"] = config.oidc_enabled
    _set("oidc_issuer_url", config.oidc_issuer_url)
    _set("oidc_client_id", config.oidc_client_id)
    _set("oidc_client_secret", config.oidc_client_secret)
    _set("oidc_scopes", config.oidc_scopes)
    _set("oidc_username_claim", config.oidc_username_claim)
    _set("oidc_groups_claim", config.oidc_groups_claim)
    _set("oidc_admin_groups", config.oidc_admin_groups)
    _set("oidc_display_name", config.oidc_display_name)
    _set("oidc_redirect_uri", config.oidc_redirect_uri)
    if config.oidc_allow_insecure_http is not None:
        _overlay["oidc_allow_insecure_http"] = config.oidc_allow_insecure_http
    for service in withheld.SERVICES:
        _overlay.update(withheld.overlay(service, config))


def apply_overlay(session: Session) -> None:
    """Replace runtime overrides with values persisted in ``system_config``."""
    config = session.get(SystemConfig, 1)
    if config is None:
        return
    # Secret-key material is intentionally environment/process supplied, never
    # persisted in SystemConfig. Keep an explicit runtime value across the
    # replacement so credentials encrypted before applying the DB overlay stay
    # decryptable (and test workers can use an isolated deterministic key).
    secret_overrides = {
        key: _overlay[key]
        for key in ("secrets_key", "secrets_key_file")
        if key in _overlay
    }
    with _overlay_lock:
        previous = _overlay.copy()
        try:
            _overlay.clear()
            _overlay.update(secret_overrides)
            if config.jwt_secret and settings.frozen.jwt_secret.strip() in (
                "",
                DEFAULT_JWT_SECRET,
            ):
                _overlay["jwt_secret"] = config.jwt_secret
            _apply_runtime_fields(config)
            apply_environment_storage_provider(session)
        except BaseException:
            _overlay.clear()
            _overlay.update(previous)
            raise


def apply_environment_storage_provider(session: Session) -> None:
    """Project new provider env input only when no DB storage source exists."""
    import os

    config = session.get(SystemConfig, 1)
    has_db_storage = config is not None and bool(
        config.storage_provider or config.storage_backend
    )
    if not has_db_storage and settings.storage_provider:
        try:
            nonsecret = _json_object(
                settings.storage_provider_config, code=_ENVIRONMENT_PROVIDER_INVALID
            )
            secrets_map = {
                str(k): str(v)
                for k, v in _json_object(
                    settings.storage_provider_secrets,
                    code=_ENVIRONMENT_PROVIDER_INVALID,
                ).items()
                if v
            }
            typed = _typed_environment_provider_config()
            typed_env_supplied = any(
                key.startswith("VAULT_")
                and key
                in {
                    "VAULT_STORAGE_ROOT",
                    "VAULT_DATA_DIR",
                    "VAULT_THUMB_DIR",
                    "VAULT_S3_BUCKET",
                    "VAULT_S3_REGION",
                    "VAULT_S3_ENDPOINT_URL",
                    "VAULT_S3_ACCESS_KEY",
                    "VAULT_S3_SECRET_KEY",
                    "VAULT_WEBDAV_ENDPOINT_URL",
                    "VAULT_WEBDAV_USERNAME",
                    "VAULT_WEBDAV_PASSWORD",
                    "VAULT_SFTP_HOST",
                    "VAULT_SFTP_PORT",
                    "VAULT_SFTP_USERNAME",
                    "VAULT_SFTP_HOST_KEY",
                    "VAULT_SFTP_PASSWORD",
                    "VAULT_SFTP_PRIVATE_KEY_PATH",
                    "VAULT_SFTP_PASSPHRASE",
                }
                for key in os.environ
            )
            if typed_env_supplied and (nonsecret or secrets_map):
                raise ValueError("storage_provider_configuration_conflict")
            if typed_env_supplied and typed:
                nonsecret = typed
            elif nonsecret or secrets_map:
                logger.warning(
                    "VAULT_STORAGE_PROVIDER_CONFIG and *_SECRETS are deprecated; "
                    "use typed provider environment fields"
                )
            parsed = merge_provider_secrets(nonsecret, secrets_map)
            if parsed.provider != settings.storage_provider:
                raise ValueError("storage_provider_config_mismatch")
            _project_provider_overlay(parsed)
        except ValueError as exc:
            _overlay["storage_provider_error"] = str(exc)
            logger.exception("environment provider configuration is invalid")


def _typed_environment_provider_config() -> dict[str, object]:
    """Build canonical provider config from scalar VAULT_* fields."""
    import os

    def supplied(name: str, value: object) -> bool:
        # Checking the process environment first keeps this boundary correct
        # for Settings instances assembled by tests or embedding applications,
        # where ``model_fields_set`` does not retain source provenance.
        if f"VAULT_{name.upper()}" in os.environ:
            return True
        try:
            return name in settings._frozen.model_fields_set  # type: ignore[attr-defined]
        except AttributeError:
            return value not in (None, "")

    provider = settings.storage_provider
    transport = provider_transport(provider)
    root = settings.storage_root.strip()
    payload: dict[str, object] = {"provider": provider}
    if root and supplied("storage_root", root):
        payload["root"] = root
    if transport == "local":
        if supplied("data_dir", settings.data_dir):
            payload["data_dir"] = str(settings.data_dir)
        if supplied("thumb_dir", settings.thumb_dir):
            payload["thumb_dir"] = str(settings.thumb_dir)
    elif transport == "s3":
        for key, env_name, value in (
            ("bucket", "s3_bucket", settings.s3_bucket),
            ("region", "s3_region", settings.s3_region),
            ("endpoint_url", "s3_endpoint_url", settings.s3_endpoint_url),
            (
                "addressing_style",
                "s3_addressing_style",
                settings.s3_addressing_style,
            ),
            ("access_key", "s3_access_key", settings.s3_access_key),
            ("secret_key", "s3_secret_key", settings.s3_secret_key),
        ):
            if value not in (None, "") and supplied(env_name, value):
                payload[key] = value
    elif transport == "webdav":
        for key, value in (
            ("endpoint_url", settings.webdav_endpoint_url),
            ("username", settings.webdav_username),
            ("password", settings.webdav_password),
        ):
            if value not in (None, "") and supplied(
                {
                    "endpoint_url": "webdav_endpoint_url",
                    "username": "webdav_username",
                    "password": "webdav_password",
                }[key],
                value,
            ):
                payload[key] = value
    elif transport == "sftp":
        for key, value in (
            ("host", settings.sftp_host),
            ("port", settings.sftp_port),
            ("username", settings.sftp_username),
            ("host_key", settings.sftp_host_key),
            ("password", settings.sftp_password),
            ("private_key_path", settings.sftp_private_key_path),
            ("passphrase", settings.sftp_passphrase),
        ):
            if value not in (None, "") and supplied(f"sftp_{key}", value):
                payload[key] = value
    # Provider alone is not a typed configuration; use the deprecated JSON only
    # when no scalar was supplied, otherwise validation must fail closed.
    return payload if len(payload) > 1 else {}


def activate_config(config: SystemConfig) -> None:
    """Merge a newly committed config into live runtime state."""
    _apply_runtime_fields(config)
    ensure_dirs()


def _apply_runtime_fields(config: SystemConfig) -> None:
    _merge_config_overlay(config)
    from app.modules.administration.artifact_cache_config import apply_cache_overlay
    from app.modules.administration.mcp_access import apply_mcp_overlay
    from app.modules.administration.mesh_workers_config import (
        apply_mesh_workers_overlay,
    )

    apply_cache_overlay(config)
    apply_mcp_overlay(config)
    apply_mesh_workers_overlay(config)


def publish_config_edit(config: SystemConfig, fields: frozenset[str]) -> None:
    """Publish only the edited runtime fields from the latest committed row.

    Unrelated edits must not activate or revalidate a legacy provider. The caller
    holds the configuration row lock so delayed publishers cannot restore stale
    values after another command commits.
    """
    from app.core.config import Settings

    for name in fields:
        if name in Settings.model_fields and name not in {
            "storage_provider",
            "storage_provider_config",
        }:
            value = getattr(config, name)
            if value is None:
                value = getattr(settings.frozen, name)
            if name in {"data_dir", "thumb_dir"}:
                value = Path(value)
            _overlay[name] = value
    for service in withheld.SERVICES:
        if fields & service.fields:
            _overlay.update(withheld.published(service, config))
    if "storage_backend" in fields and config.s3_root is not None:
        _overlay["s3_root"] = config.s3_root
    if fields & {"storage_provider", "storage_provider_config"}:
        provider = _stored_provider_config(config)
        if provider is None:
            raise ValueError(_STORED_PROVIDER_INVALID)
        _project_provider_overlay(provider)
    if fields & {
        "storage_backend",
        "data_dir",
        "thumb_dir",
        "storage_provider",
        "storage_provider_config",
    }:
        ensure_dirs()


_CREDENTIALS_WITHHELD = "storage_credentials_missing_after_restore"
_STORED_PROVIDER_INVALID = "stored_provider_configuration_invalid"
_ENVIRONMENT_PROVIDER_INVALID = "environment_provider_configuration_invalid"


def _json_object(value: str | None, *, code: str) -> dict[str, Any]:
    """Read a provider JSON column; an absent one is empty, a corrupt one raises.

    Reading corrupt JSON as ``{}`` would bind a provider without its secrets or
    drop them on the next edit, so the caller's ``code`` reports it instead.
    """
    if not value:
        return {}
    try:
        parsed = json.loads(value)
    except ValueError as exc:
        raise ValueError(code) from exc
    if not isinstance(parsed, dict):
        raise ValueError(code)
    return parsed


class StoredProviderUnreadable(ValueError):
    """The persisted provider JSON is corrupt, so its fields and secrets are unknown."""

    def __init__(self, provider: str) -> None:
        super().__init__(_STORED_PROVIDER_INVALID)
        self.provider = provider


def _stored_provider_json(
    config: SystemConfig,
) -> tuple[dict[str, Any], dict[str, str]]:
    """The stored non-secret fields and non-empty secrets of the provider row."""
    try:
        nonsecret = _json_object(
            config.storage_provider_config_json, code=_STORED_PROVIDER_INVALID
        )
        secrets_json = _json_object(
            config.storage_provider_secret_json, code=_STORED_PROVIDER_INVALID
        )
    except ValueError as exc:
        raise StoredProviderUnreadable(config.storage_provider) from exc
    return nonsecret, {str(k): str(v) for k, v in secrets_json.items() if v}


def _stored_provider_config(
    config: SystemConfig, *, entered: StorageProviderConfig | None = None
) -> StorageProviderConfig | None:
    """The stored provider, or ``None`` when there is none or it cannot be used.

    A restore without the key of its archive keeps the provider and loses its
    secrets. Those of ``entered`` complete it, to tell the storage they are for. A
    provider that needs no secret is complete already.
    """
    if not config.storage_provider or not config.storage_provider_config_json:
        return None
    try:
        nonsecret, stored_secrets = _stored_provider_json(config)
        if entered is not None and lacks_storage_credentials(config):
            _, entered_secrets = split_provider_config(entered)
            stored_secrets = entered_secrets | stored_secrets
        return merge_provider_secrets(nonsecret, stored_secrets)
    except ValueError:
        logger.exception("stored provider configuration is invalid")
        return None


def _provider_in_use() -> StorageProviderConfig | None:
    """The remote storage this process uses, with its credentials."""
    if settings.storage_provider_config:
        return parse_provider_config(json.loads(str(settings.storage_provider_config)))
    if settings.storage_backend != "s3":
        return None
    return parse_provider_config(
        {
            "provider": "s3",
            "bucket": settings.s3_bucket,
            "endpoint_url": settings.s3_endpoint_url,
            "region": settings.s3_region,
            "root": settings.s3_root,
            "access_key": settings.s3_access_key,
            "secret_key": settings.s3_secret_key,
        }
    )


def _storage_without_credentials(config: SystemConfig) -> dict[str, object]:
    if config.storage_provider:
        return _json_object(
            config.storage_provider_config_json, code=_STORED_PROVIDER_INVALID
        )
    return {
        "provider": "s3",
        "bucket": config.s3_bucket,
        "endpoint_url": config.s3_endpoint_url or "",
        "region": config.s3_region or "auto",
        "root": config.s3_root or LEGACY_S3_ROOT,
    }


def storage_bucket(config: SystemConfig) -> str | None:
    """The bucket of a configuration, or ``None`` for storage that has none."""
    try:
        bucket = _storage_without_credentials(config).get("bucket")
    except ValueError:
        return None
    return str(bucket) if bucket else None


def lacks_storage_credentials(config: SystemConfig) -> bool:
    """Whether a typed Vault cannot be opened with what its configuration holds.

    An SFTP Vault that signs in with a mounted key file has no secret to miss.
    """
    if not config.storage_provider:
        return False
    try:
        merge_provider_secrets(*_stored_provider_json(config))
    except ValueError:
        return True
    return False


def storage_credentials_in_use(config: SystemConfig) -> dict[str, str | None] | None:
    """The columns that let ``config`` reach its storage with this process's sign-in.

    ``None`` unless both name the same storage: a credential never goes to an
    endpoint, bucket or account other than the one it was entered for.
    """
    try:
        in_use = _provider_in_use()
        if in_use is None:
            return None
        _, credentials = split_provider_config(in_use)
        restored = merge_provider_secrets(
            _storage_without_credentials(config), credentials
        )
        if storage_provider_signature(restored) != storage_provider_signature(in_use):
            return None
    except ValueError:
        return None
    columns: dict[str, str | None] = {}
    if config.storage_provider:
        columns["storage_provider_secret_json"] = json.dumps(
            credentials, separators=(",", ":")
        )
    if resolve_transport(restored).kind.value == "s3":
        columns["s3_access_key"] = credentials.get("access_key")
        columns["s3_secret_key"] = credentials.get("secret_key")
    return columns


def _project_provider_overlay(config: StorageProviderConfig) -> None:
    spec = resolve_transport(config)
    _overlay["storage_provider"] = config.provider
    _overlay["storage_provider_config"] = config.model_dump_json()
    if spec.kind.value == "local":
        _overlay["storage_backend"] = "local"
        _overlay["data_dir"] = Path(str(spec.options["data_dir"]))
        _overlay["thumb_dir"] = Path(str(spec.options["thumb_dir"]))
    elif spec.kind.value == "s3":
        _overlay["storage_backend"] = "s3"
        _overlay["s3_bucket"] = str(spec.options["bucket"])
        _overlay["s3_endpoint_url"] = str(spec.options["endpoint_url"])
        _overlay["s3_region"] = str(spec.options["region"])
        _overlay["s3_addressing_style"] = str(spec.options["addressing_style"])
        _overlay["s3_access_key"] = str(spec.options["access_key"])
        _overlay["s3_secret_key"] = str(spec.options["secret_key"])
        # Keep the managed namespace alongside the compatibility S3 fields.
        # The S3 adapter must not silently collapse a typed provider root back
        # to the historical default.
        _overlay["s3_root"] = str(spec.options["root"])
    else:
        _overlay["storage_backend"] = config.provider


@guarded_storage_configuration
def update_storage_provider(
    session: Session,
    *,
    provider: str,
    raw_config: dict[str, Any],
    commit: bool = True,
    apply_runtime: bool = True,
) -> SystemConfig:
    """Validate, persist, and sanitize one discriminated provider config."""
    config = get_or_create(session, commit=commit)
    if raw_config.get("provider") != provider:
        raise ValueError("storage_provider_config_mismatch")
    parsed = resolve_requested_storage_provider(
        config, provider=provider, raw_config=raw_config
    )
    nonsecret, secrets_map = split_provider_config(parsed)
    config.storage_provider = provider
    config.storage_provider_config_json = json.dumps(nonsecret, separators=(",", ":"))
    config.storage_provider_secret_json = json.dumps(secrets_map, separators=(",", ":"))
    # Compatibility projections remain available to older releases/readers.
    spec = resolve_transport(parsed)
    config.storage_backend = (
        "s3"
        if spec.kind.value == "s3"
        else "local"
        if spec.kind.value == "local"
        else provider
    )
    if spec.kind.value == "local":
        config.data_dir = str(spec.options["data_dir"])
        config.thumb_dir = str(spec.options["thumb_dir"])
    elif spec.kind.value == "s3":
        config.s3_bucket = str(spec.options["bucket"])
        config.s3_endpoint_url = str(spec.options["endpoint_url"])
        config.s3_region = str(spec.options["region"])
        config.s3_access_key = str(spec.options["access_key"])
        config.s3_secret_key = str(spec.options["secret_key"])
    config.updated_at = utcnow()
    session.add(config)
    if commit:
        session.commit()
        session.refresh(config)
    if apply_runtime:
        _project_provider_overlay(parsed)
    return config


def resolve_requested_storage_provider(
    config: SystemConfig,
    *,
    provider: str,
    raw_config: dict[str, Any],
) -> StorageProviderConfig:

    if config.storage_provider == provider:
        # Omitted fields keep their stored values. A damaged store has none to
        # keep, so only a complete re-entry or another provider replaces it.
        try:
            prior_config, prior_secrets = _stored_provider_json(config)
        except StoredProviderUnreadable as damaged:
            try:
                return parse_provider_config(raw_config)
            except ValueError:
                # Keep the decoding failure as the cause, not the partial edit.
                raise damaged from damaged.__cause__
        merged = {**prior_config, **prior_secrets, **raw_config}
        if provider_transport(provider) == "sftp":
            if raw_config.get("password"):
                merged.pop("private_key_path", None)
                merged.pop("passphrase", None)
            elif raw_config.get("private_key_path"):
                merged.pop("password", None)
    else:
        merged = raw_config
    return parse_provider_config(merged)


def storage_provider_signature(config: StorageProviderConfig) -> tuple[object, ...]:
    # Host-key and authentication rotation must not look like a namespace
    # migration. Legacy SFTP rows may lack a host key, so build this identity
    # without crossing the stricter activation boundary in ``resolve_transport``.
    if isinstance(config, SFTPProviderConfig):
        return (
            "sftp",
            config.provider,
            f"sftp/{config.root}",
            config.host,
            config.port,
            config.username,
        )
    spec = resolve_transport(config)
    namespace_options = {
        "bucket",
        "data_dir",
        "endpoint_url",
        "host",
        "path_style",
        "port",
        "region",
        "root",
        "thumb_dir",
        "username",
    }
    return (
        spec.kind.value,
        spec.provider,
        spec.namespace,
        tuple(
            sorted(
                (key, str(value))
                for key, value in spec.options.items()
                if key in namespace_options
            )
        ),
    )


def storage_namespace_change_requires_migration(
    session: Session,
    *,
    storage_backend: str | None = None,
    data_dir: str | None = None,
    thumb_dir: str | None = None,
    s3_bucket: str | None = None,
    s3_endpoint_url: str | None = None,
    s3_region: str | None = None,
    storage_provider: str | None = None,
    storage_provider_config: dict[str, Any] | None = None,
) -> tuple[bool, StorageProviderConfig | None]:
    """Own provider projection and migration gating for config routes."""
    config = get_config(session)

    def changed(value: str | None, current: object, *, path: bool = False) -> bool:
        if value is None:
            return False
        if value == "":
            return str(current) != ""
        if path:
            return Path(value).expanduser().resolve(strict=False) != Path(
                str(current)
            ).expanduser().resolve(strict=False)
        return value != str(current)

    changed_legacy = any(
        (
            changed(storage_backend, settings.storage_backend),
            changed(data_dir, settings.data_dir, path=True),
            changed(thumb_dir, settings.thumb_dir, path=True),
            changed(s3_bucket, settings.s3_bucket),
            changed(s3_endpoint_url, settings.s3_endpoint_url),
            changed(s3_region, settings.s3_region),
        )
    )
    requested = None
    if storage_provider is not None and storage_provider_config is not None:
        requested = resolve_requested_storage_provider(
            config, provider=storage_provider, raw_config=storage_provider_config
        )
        if config.storage_provider == storage_provider:
            # A same-provider edit keeps the namespace only if it repeats the
            # stored one, which a damaged row cannot show.
            _stored_provider_json(config)
        current = (
            _restored_legacy_storage(config, requested)
            if withheld.vault_is_s3(config)
            and withheld.applies(withheld.VAULT_S3, config)
            else _stored_provider_config(config, entered=requested)
        )
        changed_legacy = current is None or (
            storage_provider_signature(current) != storage_provider_signature(requested)
        )
        # This is also the validation boundary for API updates. In particular,
        # old SFTP rows remain readable, while saving/activating one without a
        # pinned host key returns the actionable validation error.
        resolve_transport(requested)
    return changed_legacy, requested


def _restored_legacy_storage(
    config: SystemConfig, entered: StorageProviderConfig
) -> StorageProviderConfig | None:
    """The S3 settings of an earlier release, completed by the entered credentials."""
    _, credentials = split_provider_config(entered)
    try:
        return merge_provider_secrets(_storage_without_credentials(config), credentials)
    except ValueError:
        return None


def has_storage_state(session: Session) -> bool:
    """Whether changing the namespace would orphan existing domain rows."""
    from app.db.models import Collection, Document, File, Model

    return any(
        session.exec(select(table.id).limit(1)).first() is not None
        for table in (File, Document, Model, Collection)
    )


def get_sanitized_storage_provider(
    session: Session,
) -> tuple[str, dict[str, object]] | None:
    return sanitized_storage_provider(session.get(SystemConfig, 1))


def sanitized_storage_provider(
    config: SystemConfig | None,
) -> tuple[str, dict[str, object]] | None:
    """Sanitize the provider from the same row snapshot as its editing base.

    Raises ``StoredProviderUnreadable`` rather than presenting a corrupt row as a
    provider with no fields or secrets.
    """
    if config is None or not config.storage_provider:
        return None
    nonsecret, secrets_map = _stored_provider_json(config)
    return config.storage_provider, sanitized_provider_config(nonsecret, secrets_map)


def generate_signing_secret() -> str:
    return secrets.token_hex(32)


def ensure_jwt_secret(session: Session, *, allow_create: bool = True) -> None:
    """Guarantee this install does not sign tokens with the published default.

    Env wins and is never copied into the DB. Otherwise the persisted secret is
    applied, or a fresh one is generated and stored so it survives restarts —
    regenerating on every boot would log everyone out on every restart.

    Refusing to boot instead would brick every existing install, since the
    compose files default ``VAULT_JWT_SECRET`` to the shipped value.
    """
    configured_secret = settings.jwt_secret.strip()
    if configured_secret and configured_secret != DEFAULT_JWT_SECRET:
        return

    config = get_or_create(session) if allow_create else session.get(SystemConfig, 1)
    if config is None or (not allow_create and not config.jwt_secret):
        raise RuntimeError("The stateless API requires the vault signing secret")
    if config.jwt_secret:
        _overlay["jwt_secret"] = config.jwt_secret
        return

    generated = generate_signing_secret()
    config.jwt_secret = generated
    config.updated_at = utcnow()
    session.add(config)
    session.commit()
    _overlay["jwt_secret"] = generated
    logger.warning(
        "no VAULT_JWT_SECRET set — generated one and stored it in the database. "
        "Existing login sessions are now invalid. Set VAULT_JWT_SECRET "
        "(openssl rand -hex 32) to manage it yourself."
    )


@guarded_storage_configuration
def update_storage(
    session: Session,
    *,
    data_dir: Optional[str] = None,
    thumb_dir: Optional[str] = None,
) -> SystemConfig:
    """Persist storage overrides into DB + overlay dict, then mkdir."""
    config = get_or_create(session)
    if data_dir is not None:
        config.data_dir = data_dir
        _overlay["data_dir"] = Path(data_dir)
    if thumb_dir is not None:
        config.thumb_dir = thumb_dir
        _overlay["thumb_dir"] = Path(thumb_dir)
    config.updated_at = utcnow()
    session.add(config)
    session.commit()
    session.refresh(config)
    ensure_dirs()
    logger.info(
        "runtime storage updated: data_dir=%s thumb_dir=%s",
        settings.data_dir,
        settings.thumb_dir,
    )
    return config


def _env_or_default(field_name: str) -> object:
    """Return the effective env-var value for *field_name* or its model default."""
    import os

    from app.core.config import DATA_ROOT_LAYOUT, Settings

    if field_name in DATA_ROOT_LAYOUT:
        # Already resolved from VAULT_DATA_ROOT and any per-directory
        # override, where an empty override also means the layout default.
        return getattr(settings.frozen, field_name)
    env_key = f"VAULT_{field_name.upper()}"
    env_val = os.environ.get(env_key)
    if env_val is not None:
        return env_val
    field = Settings.model_fields.get(field_name)
    if field is not None and field.default is not None:
        return field.default
    return ""


@guarded_storage_configuration
def update_config(
    session: Session,
    *,
    storage_backend: Optional[str] = None,
    data_dir: Optional[str] = None,
    thumb_dir: Optional[str] = None,
    s3_bucket: Optional[str] = None,
    s3_endpoint_url: Optional[str] = None,
    s3_region: Optional[str] = None,
    s3_access_key: Optional[str] = None,
    s3_secret_key: Optional[str] = None,
    backup_retention_days: Optional[int] = None,
    storage_min_free_bytes: Optional[int] = None,
    trash_retention_days: Optional[int] = None,
    backup_s3_bucket: Optional[str] = None,
    backup_s3_endpoint_url: Optional[str] = None,
    backup_s3_region: Optional[str] = None,
    backup_s3_access_key: Optional[str] = None,
    backup_s3_secret_key: Optional[str] = None,
    oidc_enabled: Optional[bool] = None,
    oidc_issuer_url: Optional[str] = None,
    oidc_client_id: Optional[str] = None,
    oidc_client_secret: Optional[str] = None,
    oidc_scopes: Optional[str] = None,
    oidc_username_claim: Optional[str] = None,
    oidc_groups_claim: Optional[str] = None,
    oidc_admin_groups: Optional[str] = None,
    oidc_display_name: Optional[str] = None,
    oidc_redirect_uri: Optional[str] = None,
    oidc_allow_insecure_http: Optional[bool] = None,
    model_thumbnail_width: Optional[int] = None,
    model_thumbnail_supersample: Optional[ThumbnailSupersample] = None,
    commit: bool = True,
    apply_runtime: bool = True,
) -> SystemConfig:
    """Persist config overrides into DB + overlay dict.

    Pass ``None`` for a field to leave it unchanged. Pass an empty string to
    clear the override (fall back to env/default). Pass a value to set.
    """
    config = get_or_create(session, commit=commit)
    pending_overlay: dict[str, object] = {}

    def _apply_str(field_name: str, value: Optional[str]) -> None:
        if value is None:
            return
        db_val = value if value != "" else None
        setattr(config, field_name, db_val)
        effective: object = (
            db_val if db_val is not None else _env_or_default(field_name)
        )
        if field_name in ("data_dir", "thumb_dir") and effective:
            effective = Path(str(effective))
        pending_overlay[field_name] = effective

    def _apply_int(field_name: str, value: Optional[int]) -> None:
        if value is None:
            return
        db_val = value if value != -1 else None
        setattr(config, field_name, db_val)
        if db_val is not None:
            pending_overlay[field_name] = db_val
        else:
            fallback = _env_or_default(field_name)
            try:
                pending_overlay[field_name] = int(fallback or 0)
            except ValueError, TypeError:
                pending_overlay[field_name] = 30

    def _apply_bool(field_name: str, value: Optional[bool]) -> None:
        if value is None:
            return
        setattr(config, field_name, value)
        pending_overlay[field_name] = value

    _apply_str("storage_backend", storage_backend)
    _apply_str("data_dir", data_dir)
    _apply_str("thumb_dir", thumb_dir)
    _apply_str("s3_bucket", s3_bucket)
    _apply_str("s3_endpoint_url", s3_endpoint_url)
    _apply_str("s3_region", s3_region)
    _apply_str("s3_access_key", s3_access_key)
    _apply_str("s3_secret_key", s3_secret_key)
    # Legacy setup stores the effective root alongside its compatibility S3
    # fields. Existing rows are already pinned by migration/startup repair;
    # only fill a missing value from the explicit current environment during a
    # first-time legacy setup write.
    if storage_backend == "s3" and not config.storage_provider and not config.s3_root:
        config.s3_root = str(settings.s3_root)
        pending_overlay["s3_root"] = config.s3_root
    _apply_int("backup_retention_days", backup_retention_days)
    _apply_int("storage_min_free_bytes", storage_min_free_bytes)
    _apply_int("trash_retention_days", trash_retention_days)
    _apply_int("model_thumbnail_width", model_thumbnail_width)
    if model_thumbnail_supersample is not None:
        config.model_thumbnail_supersample = model_thumbnail_supersample
        pending_overlay["model_thumbnail_supersample"] = model_thumbnail_supersample
    _apply_str("backup_s3_bucket", backup_s3_bucket)
    _apply_str("backup_s3_endpoint_url", backup_s3_endpoint_url)
    _apply_str("backup_s3_region", backup_s3_region)
    _apply_str("backup_s3_access_key", backup_s3_access_key)
    _apply_str("backup_s3_secret_key", backup_s3_secret_key)
    _apply_bool("oidc_enabled", oidc_enabled)
    _apply_str("oidc_issuer_url", oidc_issuer_url)
    _apply_str("oidc_client_id", oidc_client_id)
    _apply_str("oidc_client_secret", oidc_client_secret)
    _apply_str("oidc_scopes", oidc_scopes)
    _apply_str("oidc_username_claim", oidc_username_claim)
    _apply_str("oidc_groups_claim", oidc_groups_claim)
    _apply_str("oidc_admin_groups", oidc_admin_groups)
    _apply_str("oidc_display_name", oidc_display_name)
    _apply_str("oidc_redirect_uri", oidc_redirect_uri)
    _apply_bool("oidc_allow_insecure_http", oidc_allow_insecure_http)

    config.updated_at = utcnow()
    session.add(config)
    if commit:
        session.commit()
        session.refresh(config)
    if apply_runtime:
        _overlay.update(pending_overlay)
    if (
        commit
        and apply_runtime
        and any(value is not None for value in (storage_backend, data_dir, thumb_dir))
    ):
        ensure_dirs()

    logger.info("runtime config updated")
    return config


def auto_mark_known_good_enabled(session: Session) -> bool:
    """Whether successful prints should auto-mark their revision known_good."""
    config = session.get(SystemConfig, 1)
    return True if config is None else bool(config.auto_mark_known_good)


def external_libraries_enabled(session: Session) -> bool:
    """Master opt-in switch for NAS folder mirroring. Off by default."""
    config = session.get(SystemConfig, 1)
    return False if config is None else bool(config.external_libraries_enabled)


def update_backup_schedule(
    session: Session,
    *,
    enabled: bool | None = None,
    time_utc: str | None = None,
    manual_local_enabled: bool | None = None,
    automatic_local_enabled: bool | None = None,
    commit: bool = True,
) -> SystemConfig:
    from app.modules.backups.backup_schedule import update_schedule

    return update_schedule(
        session,
        enabled=enabled,
        time_utc=time_utc,
        manual_local_enabled=manual_local_enabled,
        automatic_local_enabled=automatic_local_enabled,
        commit=commit,
    )


def notifications_enabled(session: Session) -> bool:
    """Master opt-in switch for outbound notifications. Off by default."""
    config = session.get(SystemConfig, 1)
    return False if config is None else bool(config.notifications_enabled)


def set_notifications_enabled(
    session: Session, enabled: bool, *, commit: bool = True
) -> SystemConfig:
    config = get_or_create(session, commit=commit)
    config.notifications_enabled = enabled
    config.updated_at = utcnow()
    session.add(config)
    if commit:
        session.commit()
    else:
        session.flush()
    session.refresh(config)
    return config


def spoolman_enabled(session: Session) -> bool:
    """Master opt-in switch for the Spoolman integration. Off by default."""
    config = session.get(SystemConfig, 1)
    return False if config is None else bool(config.spoolman_enabled)


def set_spoolman_enabled(
    session: Session, enabled: bool, *, commit: bool = True
) -> SystemConfig:
    config = get_or_create(session, commit=commit)
    config.spoolman_enabled = enabled
    config.updated_at = utcnow()
    session.add(config)
    if commit:
        session.commit()
        session.refresh(config)
    else:
        session.flush()
    return config


def spoolman_write_enabled(session: Session) -> bool:
    """Whether PrintStash may claim usage with confirmed ownership."""
    config = session.get(SystemConfig, 1)
    return False if config is None else bool(config.spoolman_write_enabled)


def set_spoolman_write_enabled(
    session: Session, enabled: bool, *, commit: bool = True
) -> SystemConfig:
    config = get_or_create(session, commit=commit)
    config.spoolman_write_enabled = enabled
    config.updated_at = utcnow()
    session.add(config)
    if commit:
        session.commit()
        session.refresh(config)
    else:
        session.flush()
    return config


def spoolman_write_force(session: Session) -> bool:
    """Read the legacy setting retained for historical compatibility."""
    config = session.get(SystemConfig, 1)
    return False if config is None else bool(config.spoolman_write_force)


def set_spoolman_write_force(
    session: Session, force: bool, *, commit: bool = True
) -> SystemConfig:
    config = get_or_create(session, commit=commit)
    config.spoolman_write_force = force
    config.updated_at = utcnow()
    session.add(config)
    if commit:
        session.commit()
        session.refresh(config)
    else:
        session.flush()
    return config


def spoolman_config(session: Session) -> dict:
    """Internal connection config (includes the real API key for client use)."""
    config = session.get(SystemConfig, 1)
    if config is None:
        return {"base_url": None, "api_key": None}
    return {
        "base_url": config.spoolman_base_url,
        "api_key": config.spoolman_api_key,
    }


def set_spoolman_config(
    session: Session,
    *,
    base_url: Any = _UNSET,
    api_key: Any = _UNSET,
    commit: bool = True,
) -> SystemConfig:
    """Persist base URL and/or API key. ``_UNSET`` leaves a field untouched so a
    blank/masked key from the UI never clobbers a stored secret."""
    config = get_or_create(session, commit=commit)
    if base_url is not _UNSET:
        config.spoolman_base_url = (base_url or "").strip().rstrip("/") or None
    if api_key is not _UNSET:
        key = api_key or None
        # The encrypted column intentionally uses randomized ciphertext. Keep
        # its current stored value when the actual credential has not changed.
        if key != config.spoolman_api_key:
            config.spoolman_api_key = key
    config.updated_at = utcnow()
    session.add(config)
    if commit:
        session.commit()
        session.refresh(config)
    else:
        session.flush()
    return config


def currency(session: Session) -> str:
    """ISO 4217 code used to render cost figures. Defaults to USD."""
    config = session.get(SystemConfig, 1)
    return (config.currency if config and config.currency else None) or "USD"


def _pricing_rates(config: SystemConfig | None) -> PricingRates:
    if config is None or config.pricing_defaults is None:
        return PricingRates(margin_percent=0, tax_percent=0)
    return PricingRates.model_validate(config.pricing_defaults)


def pricing_defaults(session: Session) -> PricingRates:
    return _pricing_rates(session.get(SystemConfig, 1))


def set_pricing_defaults(session: Session, rates: PricingRates) -> None:
    config = get_or_create(session, commit=False)
    config.pricing_defaults = rates.model_dump()
    config.updated_at = utcnow()
    session.add(config)


def set_currency(session: Session, code: str, *, commit: bool = True) -> SystemConfig:
    config = get_or_create(session, commit=commit)
    config.currency = code.upper() if code else None
    config.updated_at = utcnow()
    session.add(config)
    if commit:
        session.commit()
        session.refresh(config)
    return config


def set_external_libraries_enabled(
    session: Session, enabled: bool, *, commit: bool = True
) -> SystemConfig:
    config = get_or_create(session, commit=commit)
    config.external_libraries_enabled = enabled
    config.updated_at = utcnow()
    session.add(config)
    if commit:
        session.commit()
        session.refresh(config)
    return config


def set_auto_mark_known_good(
    session: Session, enabled: bool, *, commit: bool = True
) -> SystemConfig:
    config = get_or_create(session, commit=commit)
    config.auto_mark_known_good = enabled
    config.updated_at = utcnow()
    session.add(config)
    if commit:
        session.commit()
        session.refresh(config)
    return config


def set_makerworld_token(session: Session, token: str) -> SystemConfig:
    """Compatibility helper used only to clear a token from older installs."""
    del token
    config = get_or_create(session)
    config.makerworld_token = None
    config.makerworld_token_updated_at = None
    config.updated_at = utcnow()
    session.add(config)
    session.commit()
    session.refresh(config)
    _overlay.pop("makerworld_cookie", None)
    logger.info("legacy MakerWorld token cleared")
    return config


def clear_makerworld_token(session: Session) -> SystemConfig:
    """Disconnect MakerWorld: drop the stored token and the overlay cookie."""
    return set_makerworld_token(session, "")


def makerworld_status(session: Session) -> dict:
    """Compatibility status: MakerWorld connections are no longer server-side."""
    del session
    return {"connected": False, "updated_at": None}


def mark_configured(session: Session, *, commit: bool = True) -> SystemConfig:
    config = get_or_create(session, commit=commit)
    if config.configured_at is None:
        config.configured_at = utcnow()
    config.updated_at = utcnow()
    session.add(config)
    if commit:
        session.commit()
        session.refresh(config)
    return config


def get_effective_config(session: Session) -> dict:
    """Read the effective process configuration for existing runtime consumers."""
    return _configuration_values(session.get(SystemConfig, 1), for_editing=False)


def get_editing_config(config: SystemConfig | None) -> dict:
    """Read editable values from one persisted snapshot, independent of publication."""
    return _configuration_values(config, for_editing=True)


def _configuration_values(config: SystemConfig | None, *, for_editing: bool) -> dict:
    def value(name: str):
        if for_editing and config is not None:
            if withheld.hides(name, config):
                return ""
            override = getattr(config, name, None)
            return getattr(settings.frozen, name) if override is None else override
        # Before the singleton exists there are only deployment/runtime defaults.
        return getattr(settings, name)

    return {
        "storage_backend": str(value("storage_backend")),
        "data_dir": str(value("data_dir")),
        "thumb_dir": str(value("thumb_dir")),
        "s3_bucket": str(value("s3_bucket")),
        "s3_endpoint_url": str(value("s3_endpoint_url")),
        "s3_region": str(value("s3_region")),
        "s3_addressing_style": str(value("s3_addressing_style")),
        "s3_access_key": _mask_secret(str(value("s3_access_key"))),
        "s3_secret_key": _mask_secret(str(value("s3_secret_key"))),
        "has_s3_access_key": bool(value("s3_access_key")),
        "has_s3_secret_key": bool(value("s3_secret_key")),
        "backup_retention_days": int(value("backup_retention_days")),
        "automatic_backups_enabled": bool(config and config.automatic_backups_enabled),
        "automatic_backup_time_utc": (
            config.automatic_backup_time_utc if config else "02:00"
        ),
        "automatic_backup_last_attempt_at": (
            config.automatic_backup_last_attempt_at if config else None
        ),
        "manual_local_backup_enabled": (
            config.manual_local_backup_enabled if config else True
        ),
        "automatic_local_backup_enabled": (
            config.automatic_local_backup_enabled if config else True
        ),
        "storage_min_free_bytes": int(value("storage_min_free_bytes")),
        "trash_retention_days": int(value("trash_retention_days")),
        "model_thumbnail_width": int(value("model_thumbnail_width")),
        "model_thumbnail_supersample": ThumbnailSupersample(
            value("model_thumbnail_supersample")
        ),
        "backup_s3_bucket": str(value("backup_s3_bucket")),
        "backup_s3_endpoint_url": str(value("backup_s3_endpoint_url")),
        "backup_s3_region": str(value("backup_s3_region")),
        "backup_s3_access_key": _mask_secret(str(value("backup_s3_access_key"))),
        "backup_s3_secret_key": _mask_secret(str(value("backup_s3_secret_key"))),
        "has_backup_s3_access_key": bool(value("backup_s3_access_key")),
        "has_backup_s3_secret_key": bool(value("backup_s3_secret_key")),
        "has_backup_s3": bool(value("backup_s3_bucket")),
        "auto_mark_known_good": True
        if config is None
        else bool(config.auto_mark_known_good),
        "external_libraries_enabled": bool(
            config and config.external_libraries_enabled
        ),
        "notifications_enabled": bool(config and config.notifications_enabled),
        "spoolman_enabled": bool(config and config.spoolman_enabled),
        "currency": config.currency if config and config.currency else "USD",
        "pricing_defaults": _pricing_rates(config),
        "oidc_enabled": bool(value("oidc_enabled")),
        "oidc_issuer_url": str(value("oidc_issuer_url")),
        "oidc_client_id": str(value("oidc_client_id")),
        "has_oidc_client_secret": bool(value("oidc_client_secret")),
        "oidc_scopes": str(value("oidc_scopes")),
        "oidc_username_claim": str(value("oidc_username_claim")),
        "oidc_groups_claim": str(value("oidc_groups_claim")),
        "oidc_admin_groups": str(value("oidc_admin_groups")),
        "oidc_display_name": str(value("oidc_display_name")),
        "oidc_redirect_uri": str(value("oidc_redirect_uri")),
        "oidc_allow_insecure_http": bool(value("oidc_allow_insecure_http")),
    }


def _mask_secret(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 8:
        return "*" * len(value)
    return value[:4] + "*" * (len(value) - 8) + value[-4:]


def read_editing_snapshot(session: Session) -> tuple[EditingBase, dict]:
    """Capture the persisted row and history epoch in one statement."""
    from app.modules.derivatives.policy import (
        SettingName,
        effective_setting,
        render_appearance,
    )

    config, epoch = session.exec(
        select(SystemConfig, LibraryRevision.epoch)
        .select_from(LibraryRevision)
        .outerjoin(SystemConfig, col(SystemConfig.id) == 1)
        .where(col(LibraryRevision.id) == 1)
        .execution_options(populate_existing=True)
    ).one()
    # The absent singleton has its initial version; first write creates it under
    # the existing configuration lock before the atomic claim.
    base = EditingBase(
        edit_epoch=epoch,
        edit_version=1 if config is None else config.vault_edit_version,
    )
    values = get_editing_config(config)
    appearance = render_appearance(config)
    values.update(
        preview_look=appearance.look, preview_floor_grid=appearance.floor_grid
    )
    for name in SettingName:
        values[name.value] = effective_setting(config, name)
    try:
        provider = sanitized_storage_provider(config)
    except StoredProviderUnreadable as exc:
        # Keep the rest of Settings readable; the flag is the visible error and
        # the overlay already keeps storage offline.
        logger.exception("stored provider configuration is unreadable")
        values["storage_provider"] = exc.provider
        values["storage_provider_unreadable"] = True
        return base, values
    if provider is not None:
        values["storage_provider"], values["storage_provider_config"] = provider
    return base, values
