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
    IngestRequest,
    McpOAuthKind,
    McpOAuthRecord,
    NotificationChannel,
    Printer,
    ProviderConnection,
    StorageConnection,
    SystemConfig,
    User,
    VaultMigrationRun,
)
from app.db.models.cameras import PrinterCamera
from app.db.models.energy import EnergyConnection, EnergyCredential
from app.db.models.inference import InferenceEndpoint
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
        _Rule(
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
                )
            ),
            _Named(lost.PRINTER, col(Printer.name), live(Printer)),
        ),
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
            (_Clear(("config_json",), {"config_json": "{}", "enabled": False}),),
            _Named(lost.NOTIFICATION_CHANNEL, col(NotificationChannel.name)),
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
    live_config = _live_hosts()
    engine = create_engine(
        URL.create("sqlite", database=str(database_path)), hide_parameters=True
    )
    try:
        with Session(engine) as session:
            hosted = _forget_hosted(session)
            forgotten = [_forget(session, rule) for rule in _rules()]
            unreadable = bool(hosted) or any(found for found, _ in forgotten)
            lost = _settle_hosted(session, hosted, live_config, unreadable=unreadable)
            lost += [credential for _, named in forgotten for credential in named]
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


def _live_hosts() -> SystemConfig:
    """Where this server puts each service, read without asking for a readable secret.

    A live value nobody can read must not stop the restore that replaces it.
    """
    names = sorted({"storage_provider"}.union(*(service.fields for service in _HOSTED)))
    with get_session_factory().scoped_session() as session:
        row = session.execute(
            select(
                *(type_coerce(col(getattr(SystemConfig, name)), Text) for name in names)
            )
        ).first()
    config = SystemConfig()
    for name, value in zip(names, row or (), strict=row is not None):
        readable = secrets.is_readable(value)
        setattr(config, name, secrets.decrypt_secret(value) if readable else value)
    return config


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
    lost: frozenset[tuple[str, ...]],
    live_config: SystemConfig,
    *,
    unreadable: bool,
) -> list[LostCredential]:
    """Decide what each service may sign in with, and name those left without.

    Reads the whole configuration, so the rest of it has to be readable by now.
    """
    config = session.exec(select(SystemConfig)).first()
    if config is None or not unreadable:
        return []
    named = []
    if config.storage_provider:
        if (
            _TYPED_STORAGE in lost
            and not _adopt_storage_in_use(session, config)
            and runtime_config.lacks_storage_credentials(config)
        ):
            named.append(withheld.VAULT_S3)
    elif _withholds(withheld.VAULT_S3, config, live_config, lost) and not (
        withheld.VAULT_S3.secrets in lost and _adopt_storage_in_use(session, config)
    ):
        _withhold(session, withheld.VAULT_S3)
        if withheld.vault_is_s3(config):
            named.append(withheld.VAULT_S3)
    for service in (withheld.SIGN_IN, withheld.BACKUP_S3):
        if _withholds(service, config, live_config, lost):
            _withhold(session, service)
            named.append(service)
    return [_HOSTED[service](config) for service in named]


def _withholds(
    service: withheld.Service,
    config: SystemConfig,
    live_config: SystemConfig,
    lost: frozenset[tuple[str, ...]],
) -> bool:
    """Whether the environment's secret must not go where this archive puts a service."""
    target = withheld.configured_target(service, config)
    trusted = target is not None and target in (
        withheld.environment_target(service),
        withheld.configured_target(service, live_config),
    )
    if service.secrets in lost:
        return not (trusted and withheld.environment_holds(service))
    complete = all(getattr(config, name) for name in service.secrets)
    if target is None or trusted or complete:
        return False
    return service is not withheld.SIGN_IN or withheld.environment_holds(service)


def _withhold(session: Session, service: withheld.Service) -> None:
    session.execute(
        update(SystemConfig).values(dict.fromkeys(service.secrets, withheld.WITHHELD))
    )


def _adopt_storage_in_use(session: Session, config: SystemConfig) -> bool:
    """Keep the credentials in use here, if they open the storage of the archive."""
    in_use = runtime_config.storage_credentials_in_use(config)
    if in_use is None:
        return False
    session.execute(update(SystemConfig).values(in_use))
    return True


def _forget(session: Session, rule: _Rule) -> tuple[bool, list[LostCredential]]:
    """Whether the archive held something unreadable, and what to enter again."""
    found = [
        (loss, _unreadable(session, rule.model, loss.columns, rule.only))
        for loss in rule.losses
    ]
    named = _name(session, rule, {key for _, keys in found for key in keys})
    for loss, keys in found:
        _lose(session, rule.model, loss, keys)
    return any(keys for _, keys in found), named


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
