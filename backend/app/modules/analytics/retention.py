"""Resolve a per-vault telemetry policy against the deployment default."""

from enum import StrEnum

from pydantic import BaseModel
from sqlalchemy import update
from sqlmodel import Session, col

from app.core.config import settings
from app.core.telemetry_retention import (
    Days,
    Forever,
    Inherit,
    Retention,
    RetentionSelection,
    decode_retention,
    encode_retention,
)
from app.db.models import SystemConfig


class RetentionSource(StrEnum):
    DEFAULT = "default"
    ENVIRONMENT = "environment"
    SETTINGS = "settings"


class RetentionSettings(BaseModel):
    effective: Retention
    inherited: Retention
    source: RetentionSource
    selection: RetentionSelection


class UpdateRetention(BaseModel):
    selection: RetentionSelection
    expected: RetentionSettings
    confirm_reduction: bool = False


class RetentionConflict(Exception):
    pass


class RetentionConfirmationRequired(Exception):
    pass


def read_retention(config: SystemConfig | None) -> RetentionSettings:
    configured = settings.analytics_telemetry_retention
    if configured is not None:
        inherited = decode_retention(configured)
    else:
        inherited = Days(days=settings.analytics_telemetry_retention_days)
    if config is not None and config.analytics_telemetry_retention is not None:
        override = decode_retention(config.analytics_telemetry_retention)
        return RetentionSettings(
            effective=override,
            inherited=inherited,
            source=RetentionSource.SETTINGS,
            selection=override,
        )
    env_configured = configured is not None or (
        "analytics_telemetry_retention_days" in settings.frozen.model_fields_set
    )
    return RetentionSettings(
        effective=inherited,
        inherited=inherited,
        selection=Inherit(),
        source=RetentionSource.ENVIRONMENT
        if env_configured
        else RetentionSource.DEFAULT,
    )


def retention_days(session: Session) -> int | None:
    effective = read_retention(session.get(SystemConfig, 1)).effective
    return effective.days if isinstance(effective, Days) else None


def update_retention(
    session: Session, config: SystemConfig, body: UpdateRetention
) -> RetentionSettings:
    current = read_retention(config)
    if current != body.expected:
        raise RetentionConflict
    selected = body.selection
    desired = current.inherited if isinstance(selected, Inherit) else selected
    reduction = isinstance(desired, Days) and (
        isinstance(current.effective, Forever) or desired.days < current.effective.days
    )
    if reduction and not body.confirm_reduction:
        raise RetentionConfirmationRequired
    encoded = None if isinstance(selected, Inherit) else encode_retention(selected)
    result = session.execute(
        update(SystemConfig)
        .where(
            col(SystemConfig.id) == config.id,
            col(SystemConfig.analytics_telemetry_retention)
            == config.analytics_telemetry_retention,
        )
        .values(analytics_telemetry_retention=encoded)
        .returning(col(SystemConfig.id))
    ).scalar_one_or_none()
    if result is None:
        raise RetentionConflict
    session.refresh(config)
    return read_retention(config)
