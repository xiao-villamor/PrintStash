"""Drop what the staged snapshot holds encrypted with a key this server lacks.

An archive does not hold its key, so a restore after a total loss finds secrets it
cannot read. One PrintStash made for itself is made again. One a person typed becomes
absent, as if never entered, and is named so it can be entered again. The swap then
publishes the snapshot with that already decided: no reader meets a value it cannot
read, and a restore that stops before the swap changed nothing. The reasoning is in
docs/adr/0008-restored-secrets.md.
"""

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from itertools import batched
from pathlib import Path
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    SQLColumnExpression,
    Text,
    delete,
    func,
    inspect,
    null,
    or_,
    type_coerce,
    update,
)
from sqlalchemy.engine import URL
from sqlmodel import Session, SQLModel, col, create_engine, select

from app.core import secrets
from app.db.models import (
    ArtifactUploadSession,
    AuditLog,
    FailureDetector,
    IngestRequest,
    McpOAuthKind,
    McpOAuthRecord,
    NotificationChannel,
    Printer,
    PrinterBedLabel,
    ProviderConnection,
    StorageConnection,
    SystemConfig,
    TelegramBot,
    TelegramChat,
    User,
    VaultMigrationRun,
)
from app.db.models.cameras import PrinterCamera
from app.db.models.energy import EnergyConnection, EnergyCredential
from app.db.models.inference import InferenceEndpoint
from app.db.models.octoprint_keys import OctoPrintKeyRequest
from app.db.models.rustic import RepositoryState, RusticRepository
from app.db.scopes import live
from app.db.session import get_session_factory
from app.modules.administration import audit, runtime_config
from app.modules.administration import withheld_secrets as withheld
from app.modules.backups.backup.contracts import LostCredential, LostCredentialKind
from app.modules.backups.backup.restore_access import known_actor

type _RowKey = int | str | UUID

_ACTION = "restore.credentials_lost"
_BATCH = 500
_SETTLED_MIGRATION = ("active", "cleaned", "discarded", "complete")
_TYPED_STORAGE = ("storage_provider_secret_json",)
_HOSTED: Mapping[withheld.Service, Callable[[SystemConfig], LostCredential]] = {
    withheld.VAULT_S3: lambda config: LostCredential(
        LostCredentialKind.STORAGE, runtime_config.storage_bucket(config)
    ),
    withheld.SIGN_IN: lambda _: LostCredential(
        LostCredentialKind.SIGN_IN_PROVIDER, None
    ),
    withheld.BACKUP_S3: lambda config: LostCredential(
        LostCredentialKind.BACKUP_STORAGE, config.backup_s3_bucket
    ),
}


@dataclass(frozen=True)
class _Clear:
    """Columns that mean nothing without each other, and their values when absent."""

    columns: tuple[str, ...]
    absent: Mapping[str, object]


@dataclass(frozen=True)
class _Drop:
    """Columns the row cannot exist without."""

    columns: tuple[str, ...]


@dataclass(frozen=True)
class _Named:
    """What a person has to enter again for a row, if ``where`` holds for it."""

    kind: LostCredentialKind
    name: SQLColumnExpression[str | None] | None = None
    where: ColumnElement[bool] | None = None
    once_per_name: bool = False


@dataclass(frozen=True)
class _Rule:
    model: type[SQLModel]
    losses: tuple[_Clear | _Drop, ...]
    named: _Named | None = None
    only: ColumnElement[bool] | None = None


def _cleared(*columns: str, **also: object) -> _Clear:
    return _Clear(columns, dict.fromkeys(columns) | also)


def _printer_rule() -> _Rule:
    return _Rule(
        Printer,
        tuple(
            _cleared(column)
            for column in (
                "api_key",
                "bambu_access_code",
                "prusalink_password",
                "prusalink_api_key",
                "elegoo_centauri_access_code",
                "octoprint_api_key",
                "flashforge_check_code",
                "duet_password",
                "raise3d_password",
            )
        ),
        _Named(LostCredentialKind.PRINTER, col(Printer.name), live(Printer)),
    )


def _storage_credentials() -> tuple[_Rule, ...]:
    lost = LostCredentialKind
    return (
        _Rule(
            StorageConnection,
            (_Clear(("secret_json",), {"secret_json": "{}"}),),
            _Named(
                lost.STORAGE_CONNECTION,
                col(StorageConnection.name),
                func.coalesce(
                    func.json_extract(
                        col(StorageConnection.config_json), "$.private_key_path"
                    ),
                    "",
                )
                == "",
            ),
        ),
        _Rule(
            RusticRepository,
            (
                _cleared(
                    "password_secret",
                    state=RepositoryState.LOCKED,
                    enabled=False,
                    automatic=False,
                ),
            ),
            _Named(lost.BACKUP_STORAGE, col(RusticRepository.name)),
        ),
    )


def _rules() -> tuple[_Rule, ...]:
    lost = LostCredentialKind
    camera_printer = (
        select(Printer.name)
        .where(col(Printer.id) == col(PrinterCamera.printer_id), live(Printer))
        .scalar_subquery()
    )
    energy_name = (
        select(EnergyConnection.name)
        .where(col(EnergyConnection.id) == col(EnergyCredential.connection_id))
        .scalar_subquery()
    )
    account = (
        select(User.username)
        .where(col(User.id) == col(ProviderConnection.user_id))
        .scalar_subquery()
    )
    return (
        _Rule(
            SystemConfig,
            (
                _Clear(
                    ("jwt_secret",),
                    {"jwt_secret": runtime_config.generate_signing_secret()},
                ),
                _cleared("makerworld_token", makerworld_token_updated_at=None),
            ),
        ),
        _Rule(SystemConfig, (_cleared("spoolman_api_key"),), _Named(lost.SPOOLMAN)),
        _printer_rule(),
        _Rule(OctoPrintKeyRequest, (_Drop(("app_token", "api_key")),)),
        _Rule(PrinterBedLabel, (_Drop(("token",)),)),
        _Rule(
            PrinterCamera,
            (_Drop(("url", "stream_url", "credential")),),
            _Named(
                lost.CAMERA,
                col(PrinterCamera.name) + " (" + camera_printer + ")",
                camera_printer.is_not(None),
            ),
        ),
        _Rule(
            EnergyCredential,
            (_Drop(("endpoint", "username", "token")),),
            _Named(lost.ENERGY_METER, energy_name),
        ),
        _Rule(
            FailureDetector, (_cleared("access_token"),), _Named(lost.FAILURE_DETECTOR)
        ),
        *_storage_credentials(),
        _Rule(
            VaultMigrationRun,
            (
                _Clear(
                    ("source_config", "destination_config"),
                    {
                        "source_config": "{}",
                        "destination_config": "{}",
                        "state": "discarded",
                        "error_code": "migration_credentials_lost",
                    },
                ),
            ),
            _Named(
                lost.STORAGE_MIGRATION,
                func.json_extract(
                    col(VaultMigrationRun.destination_summary_json), "$.provider"
                ),
            ),
            only=col(VaultMigrationRun.state).not_in(_SETTLED_MIGRATION),
        ),
        _Rule(
            VaultMigrationRun,
            (
                _Clear(
                    ("source_config", "destination_config"),
                    {"source_config": "{}", "destination_config": "{}"},
                ),
            ),
        ),
        _Rule(
            NotificationChannel,
            (_Clear(("config_json",), {"config_json": "{}"}),),
            only=col(NotificationChannel.id).in_(select(TelegramChat.channel_id)),
        ),
        _Rule(
            NotificationChannel,
            (_Clear(("config_json",), {"config_json": "{}", "enabled": False}),),
            _Named(lost.NOTIFICATION_CHANNEL, col(NotificationChannel.name)),
        ),
        _Rule(
            TelegramBot,
            (_Drop(("access_token",)),),
            _Named(lost.TELEGRAM_BOT, col(TelegramBot.username)),
        ),
        _Rule(
            ProviderConnection,
            (_Drop(("access_token", "refresh_token", "credential_secret")),),
            _Named(
                lost.MODEL_SITE,
                type_coerce(col(ProviderConnection.provider), Text)
                + " ("
                + account
                + ")",
            ),
        ),
        _Rule(
            InferenceEndpoint,
            (
                _Clear(
                    ("api_key", "headers_json"), {"api_key": "", "headers_json": "{}"}
                ),
            ),
            _Named(
                lost.AI_ENDPOINT,
                func.json_extract(col(InferenceEndpoint.config_json), "$.model"),
                once_per_name=True,
            ),
        ),
        _Rule(
            McpOAuthRecord,
            (_Drop(("payload",)),),
            only=col(McpOAuthRecord.kind) == McpOAuthKind.CLIENT,
        ),
        _Rule(
            IngestRequest,
            (_cleared("source_credential"),),
            _Named(
                lost.IMPORT,
                func.coalesce(
                    col(IngestRequest.model_name), col(IngestRequest.original_filename)
                ),
            ),
        ),
        _Rule(ArtifactUploadSession, (_cleared("protected_native_id"),)),
    )


def forget_unreadable_secrets(database_path: Path) -> None:
    """Leave the snapshot without a value this server cannot read, and audit which."""
    actor_id, ip = audit.current_audit_context()
    live = _live_services()
    engine = create_engine(
        URL.create("sqlite", database=str(database_path)), hide_parameters=True
    )
    try:
        with Session(engine) as session:
            unreadable = _forget_hosted(session)
            entered = [lost for rule in _rules() for lost in _forget(session, rule)]
            lost = _settle_hosted(session, unreadable, live) + entered
            audit.record(
                session,
                action=_ACTION,
                resource_type="backup",
                actor_id=known_actor(session, actor_id),
                ip=ip,
                diff={"lost_credentials": [asdict(credential) for credential in lost]},
            )
    finally:
        engine.dispose()


def reported_losses() -> list[LostCredential]:
    """What the restore that produced the live database could not read.

    Read from its audit row, because a restore finished by a later attempt no longer
    has the values to look at.
    """
    with get_session_factory().scoped_session() as session:
        recorded = session.exec(
            select(AuditLog.diff_json)
            .where(AuditLog.action == _ACTION)
            .order_by(col(AuditLog.id).desc())
            .limit(1)
        ).first()
    if recorded is None:
        return []
    return [
        LostCredential(LostCredentialKind(entry["kind"]), entry["name"])
        for entry in json.loads(recorded)["lost_credentials"]
    ]


@dataclass(frozen=True)
class _InUse:
    """Where this server had a service, and the secrets it had saved for it there."""

    target: withheld.Target
    secrets: Mapping[str, str | None]


def _live_services() -> Mapping[withheld.Service, _InUse]:
    """The services an administrator of this server connected.

    A host that an earlier restore left unconfirmed is not one. Neither is one whose
    secret nobody can read, and that must not stop the restore that replaces it.
    """
    names = sorted(
        {"storage_provider", "storage_backend"}.union(
            *(service.fields for service in _HOSTED)
        )
    )
    with get_session_factory().scoped_session() as session:
        row = session.execute(
            select(
                *(type_coerce(col(getattr(SystemConfig, name)), Text) for name in names)
            )
        ).first()
    if row is None:
        return {}
    stored: dict[str, str | None] = dict(zip(names, row, strict=True))
    config = SystemConfig()
    for name, value in stored.items():
        readable = secrets.is_readable(value)
        setattr(config, name, secrets.decrypt_secret(value) if readable else value)
    live = {}
    for service in _HOSTED:
        target = withheld.target_of(service, config)
        if (
            target is None
            or withheld.is_marked(service, config)
            or not all(secrets.is_readable(stored[name]) for name in service.secrets)
            or (service is withheld.VAULT_S3 and not _is_untyped_s3(config))
        ):
            continue
        live[service] = _InUse(
            target, {name: getattr(config, name) for name in service.secrets}
        )
    return live


def _is_untyped_s3(config: SystemConfig) -> bool:
    return not config.storage_provider and withheld.vault_is_s3(config)


def _forget_hosted(session: Session) -> frozenset[tuple[str, ...]]:
    """Clear the unreadable secrets of services at a host the archive names."""
    lost = set()
    for columns in (_TYPED_STORAGE, *(service.secrets for service in _HOSTED)):
        if keys := _unreadable(session, SystemConfig, columns, None):
            _lose(session, SystemConfig, _cleared(*columns), keys)
            lost.add(columns)
    return frozenset(lost)


def _settle_hosted(
    session: Session,
    unreadable: frozenset[tuple[str, ...]],
    live: Mapping[withheld.Service, _InUse],
) -> list[LostCredential]:
    """Decide what each service may sign in with, and name those left without.

    Reads the whole configuration, so the rest of it has to be readable by now.
    """
    config = session.exec(select(SystemConfig)).first()
    if config is None:
        return []
    named = []
    if config.storage_provider:
        if _typed_storage_is_lost(session, config, unreadable):
            named.append(withheld.VAULT_S3)
    elif _withholds(session, withheld.VAULT_S3, config, unreadable, live):
        if withheld.vault_is_s3(config):
            named.append(withheld.VAULT_S3)
    for service in (withheld.SIGN_IN, withheld.BACKUP_S3):
        if _withholds(session, service, config, unreadable, live):
            named.append(service)
    return [_HOSTED[service](config) for service in named]


def _typed_storage_is_lost(
    session: Session, config: SystemConfig, unreadable: frozenset[tuple[str, ...]]
) -> bool:
    """Whether the Vault stays without credentials, lost now or in an earlier restore."""
    if config.storage_provider_secret_json not in (None, "", "{}"):
        return False
    lacking = runtime_config.lacks_storage_credentials(config)
    if not lacking and _TYPED_STORAGE not in unreadable:
        return False
    return not _adopt_storage_in_use(session, config) and lacking


def _withholds(
    session: Session,
    service: withheld.Service,
    config: SystemConfig,
    unreadable: frozenset[tuple[str, ...]],
    live: Mapping[withheld.Service, _InUse],
) -> bool:
    """Settle a service the archive brings without its own secrets.

    At the host where this server had it, it keeps what this server used. At the host
    the environment names, it uses the environment. Anywhere else, and where the secret
    it had cannot be replaced, it is withheld. Storage without a bucket is not in use,
    but a lost sign-in secret counts even if the issuer was in another environment.
    """
    archived = [getattr(config, name) for name in service.secrets]
    if all(archived):
        return False
    had_secret = service.secrets in unreadable or any(
        value is not None for value in archived
    )
    target = withheld.target_of(service, config)
    from_environment = withheld.environment_holds(service)
    names_host = any(getattr(config, name) for name in service.target)
    configured = target is not None or service is withheld.SIGN_IN
    in_use = live.get(service)
    if in_use is not None and in_use.target == target:
        if any(in_use.secrets.values()) or from_environment or not had_secret:
            _keep(session, in_use.secrets)
            return False
    elif target == withheld.target_of(service, None) and (
        target is not None or not names_host
    ):
        if not configured or from_environment or not had_secret:
            _keep(session, dict.fromkeys(service.secrets))
            return False
    elif service is withheld.SIGN_IN and not from_environment and not had_secret:
        return False
    if service is withheld.VAULT_S3 and _adopt_storage_in_use(session, config):
        return False
    _keep(session, dict.fromkeys(service.secrets, withheld.WITHHELD))
    return configured


def _keep(session: Session, columns: Mapping[str, str | None]) -> None:
    session.execute(update(SystemConfig).values(dict(columns)))


def _adopt_storage_in_use(session: Session, config: SystemConfig) -> bool:
    """Keep the credentials in use here, if they open the storage of the archive."""
    in_use = runtime_config.storage_credentials_in_use(config)
    if in_use is None:
        return False
    _keep(session, in_use)
    return True


def _forget(session: Session, rule: _Rule) -> list[LostCredential]:
    found = [
        (loss, _unreadable(session, rule.model, loss.columns, rule.only))
        for loss in rule.losses
    ]
    named = _name(session, rule, {key for _, keys in found for key in keys})
    for loss, keys in found:
        _lose(session, rule.model, loss, keys)
    return named


def _primary_key(model: type[SQLModel]) -> ColumnElement[_RowKey]:
    return inspect(model).primary_key[0]


def _unreadable(
    session: Session,
    model: type[SQLModel],
    columns: tuple[str, ...],
    only: ColumnElement[bool] | None,
) -> list[_RowKey]:
    """The rows with a value among ``columns`` this server has no key for."""
    stored = [type_coerce(col(getattr(model, column)), Text) for column in columns]
    query = select(_primary_key(model), *stored).where(
        or_(*(value.is_not(None) for value in stored))
    )
    if only is not None:
        query = query.where(only)
    return [
        key
        for key, *values in session.execute(query)
        if not all(secrets.is_readable(value) for value in values)
    ]


def _name(session: Session, rule: _Rule, keys: set[_RowKey]) -> list[LostCredential]:
    """What to enter again for these rows, read before anything about them changes."""
    named = rule.named
    if named is None:
        return []
    key = _primary_key(rule.model)
    names: list[str | None] = []
    for batch in batched(sorted(keys, key=str), _BATCH, strict=False):
        query = select(null() if named.name is None else named.name).select_from(
            rule.model
        )
        query = query.where(key.in_(batch)).order_by(key)
        if named.where is not None:
            query = query.where(named.where)
        names += session.execute(query).scalars()
    if named.once_per_name:
        names = list(dict.fromkeys(names))
    return [LostCredential(named.kind, name) for name in names]


def _lose(
    session: Session,
    model: type[SQLModel],
    loss: _Clear | _Drop,
    keys: Sequence[_RowKey],
) -> None:
    key = _primary_key(model)
    for batch in batched(keys, _BATCH, strict=False):
        match loss:
            case _Clear(absent=absent):
                session.execute(update(model).where(key.in_(batch)).values(**absent))
            case _Drop():
                session.execute(delete(model).where(key.in_(batch)))
