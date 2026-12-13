"""Administrative alert settings and redacted episode summaries."""

from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from app.db.models.energy_alerts import (
    MAX_DEVIATION_PERCENT,
    MAX_IDLE_WATTS,
    MAX_WINDOW_MINUTES,
    MIN_WINDOW_MINUTES,
    EnergyAlertKind,
)
from app.modules.printing.expenses.money import (
    CURRENCY_PATTERN,
    INT64_MAX,
    MAX_TECHNICAL_AMOUNT,
)


class CostReference(BaseModel):
    model_config = ConfigDict(extra="forbid")

    currency: Annotated[str, Field(pattern=CURRENCY_PATTERN)]
    amount_per_hour: Annotated[
        Decimal, Field(gt=0, le=MAX_TECHNICAL_AMOUNT, decimal_places=6, max_digits=19)
    ]


MAX_REFERENCES = 12


class HealthRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    window_minutes: Annotated[int, Field(ge=MIN_WINDOW_MINUTES, le=MAX_WINDOW_MINUTES)]


class CredentialRule(HealthRule):
    kind: Literal[EnergyAlertKind.CREDENTIAL]


class MissingDataRule(HealthRule):
    kind: Literal[EnergyAlertKind.MISSING_DATA]


class MeasuredRule(HealthRule):
    min_coverage_percent: Annotated[int, Field(ge=1, le=100)]


class HighIdleRule(MeasuredRule):
    kind: Literal[EnergyAlertKind.HIGH_IDLE]
    threshold: Annotated[int, Field(ge=1, le=MAX_IDLE_WATTS)]


class CostDeviationRule(MeasuredRule):
    kind: Literal[EnergyAlertKind.COST_DEVIATION]
    threshold: Annotated[int, Field(ge=1, le=MAX_DEVIATION_PERCENT)]
    references: Annotated[list[CostReference], Field(max_length=MAX_REFERENCES)]

    @model_validator(mode="after")
    def validate_references(self) -> "CostDeviationRule":
        if self.enabled and not self.references:
            raise ValueError("An enabled cost rule needs a reference")
        if len({item.currency for item in self.references}) != len(self.references):
            raise ValueError("Only one reference per currency is allowed")
        return self


RuleSettings = Annotated[
    CredentialRule | MissingDataRule | HighIdleRule | CostDeviationRule,
    Field(discriminator="kind"),
]
Version = Annotated[int, Field(ge=1, le=INT64_MAX)]


class RuleWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    previous_version: Version | None
    settings: RuleSettings


class RuleRead(BaseModel):
    version: Version | None
    settings: RuleSettings


class EpisodeRead(BaseModel):
    kind: EnergyAlertKind
    opened_at: AwareDatetime
    recovered_at: AwareDatetime | None


class AlertsRead(BaseModel):
    rules: list[RuleRead]
    episodes: list[EpisodeRead]
