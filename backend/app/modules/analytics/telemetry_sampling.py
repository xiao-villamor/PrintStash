"""Resolve whether and how often printer telemetry is sampled.

An administrator's choice from first-run setup or Settings is stored on
``SystemConfig`` and wins; a null column falls back to
``VAULT_ANALYTICS_TELEMETRY_ENABLED`` and ``VAULT_ANALYTICS_TELEMETRY_INTERVAL``,
then to the built-in default. The schedule reads this on every pass, so a change
applies to the next sample without a restart.
"""

from enum import StrEnum

from pydantic import BaseModel
from sqlmodel import Session

from app.core.config import settings
from app.core.telemetry_sampling import TelemetryInterval
from app.db.models import SystemConfig
from app.modules.analytics.configuration import configured_analytics


class SamplingSource(StrEnum):
    DEFAULT = "default"
    ENVIRONMENT = "environment"
    SETTINGS = "settings"


class TelemetrySampling(BaseModel):
    enabled: bool
    interval: TelemetryInterval
    source: SamplingSource
    # False when this deployment has no analytics store to sample into, such as
    # split workers; the choice is still saved and applies once one exists.
    available: bool


class UpdateTelemetrySampling(BaseModel):
    enabled: bool
    interval: TelemetryInterval


def _source(config: SystemConfig | None) -> SamplingSource:
    if config is not None and (
        config.analytics_telemetry_enabled is not None
        or config.analytics_telemetry_interval is not None
    ):
        return SamplingSource.SETTINGS
    chosen = settings.frozen.model_fields_set
    if {"analytics_telemetry_enabled", "analytics_telemetry_interval"} & chosen:
        return SamplingSource.ENVIRONMENT
    return SamplingSource.DEFAULT


def _choice(config: SystemConfig | None) -> tuple[bool, TelemetryInterval]:
    enabled = settings.analytics_telemetry_enabled
    interval = settings.analytics_telemetry_interval
    if config is not None and config.analytics_telemetry_enabled is not None:
        enabled = config.analytics_telemetry_enabled
    if config is not None and config.analytics_telemetry_interval is not None:
        interval = config.analytics_telemetry_interval
    return enabled, interval


def active_interval(session: Session) -> TelemetryInterval | None:
    """Read only the vault choice, without probing analytics storage."""
    enabled, interval = _choice(session.get(SystemConfig, 1))
    return interval if enabled else None


def read_sampling(config: SystemConfig | None) -> TelemetrySampling:
    enabled, interval = _choice(config)
    return TelemetrySampling(
        enabled=enabled,
        interval=interval,
        source=_source(config),
        available=configured_analytics() is not None,
    )


def current_sampling(session: Session) -> TelemetrySampling:
    return read_sampling(session.get(SystemConfig, 1))


def update_sampling(
    session: Session, config: SystemConfig, body: UpdateTelemetrySampling
) -> TelemetrySampling:
    config.analytics_telemetry_enabled = body.enabled
    config.analytics_telemetry_interval = body.interval
    session.add(config)
    session.flush()
    return read_sampling(config)
