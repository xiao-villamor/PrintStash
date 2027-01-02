"""Inputs and receipts for per-piece production costing."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.db.models.expense_catalog import ExpenseScope
from app.schemas.editing import EditingBase
from app.schemas.expense_catalog import ExpenseCopy, SelectedExpenses
from app.schemas.expenses import DecimalText, Rate

Amount = Annotated[float, Field(ge=0, le=1_000_000)]
Label = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
]


class PrinterExpenses(BaseModel):
    model_config = ConfigDict(extra="forbid")

    acquisition_cost: Amount
    lifetime_hours: Annotated[float, Field(ge=1, le=1_000_000)]
    lifetime_maintenance: Amount
    power_watts: Amount
    electricity_per_kwh: Amount
    extra_per_hour: Amount
    failure_rate_percent: Annotated[float, Field(ge=0, le=99.99)] = 0


class PricingRates(BaseModel):
    model_config = ConfigDict(extra="forbid")

    margin_percent: Annotated[float, Field(ge=0, le=99.99)]
    tax_percent: Annotated[float, Field(ge=0, le=100)]


class PricingTemplateCreate(PricingRates):
    name: Label


class PricingTemplateUpdate(PricingTemplateCreate):
    """New values, and the values the editor started from."""

    expected: PricingTemplateCreate


class PricingTemplateRead(PricingTemplateCreate):
    id: str


class CostedMaterial(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Label
    grams: Amount
    cost_per_kg: Amount
    spool_id: Annotated[int, Field(gt=0)] | None = None


class CostedPrinter(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Label
    expenses: PrinterExpenses


class ProductionInputs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pieces: Annotated[int, Field(strict=True, ge=1, le=100_000)]
    print_minutes: Amount
    materials: Annotated[list[CostedMaterial], Field(min_length=1, max_length=32)]
    printer: CostedPrinter | None
    pricing: PricingRates


PreviewHash = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]


class ArtifactBudgetInputs(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    commission_rate: Rate = Decimal(0)
    lines: SelectedExpenses = ()

    @model_validator(mode="after")
    def artifact_scopes(self) -> Self:
        if any(
            line.scope
            not in (ExpenseScope.ATTEMPT, ExpenseScope.LOT, ExpenseScope.PIECE)
            for line in self.lines
        ):
            raise ValueError("Artifact budgets accept attempt, lot and piece scopes")
        return self


class ArtifactBudgetPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    budget_version: Literal[2]
    estimate: ProductionInputs
    budget: ArtifactBudgetInputs


class ArtifactCostingUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    estimate: ProductionInputs | None
    budget_version: Literal[2] | None = None
    budget: ArtifactBudgetInputs | None = None
    preview_hash: PreviewHash | None = None

    @model_validator(mode="after")
    def complete_budget_command(self) -> Self:
        if self.budget_version == 2 and self.estimate is not None:
            if self.budget is None or self.preview_hash is None:
                raise ValueError(
                    "Saving a version 2 budget requires inputs and preview hash"
                )
        elif self.budget is not None or self.preview_hash is not None:
            raise ValueError("Budget inputs are only accepted when saving version 2")
        return self


class ProductionEstimate(ProductionInputs):
    currency: Annotated[str, Field(min_length=3, max_length=3)]


class ArtifactBudgetSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    commission_rate: Rate
    currency_exponent: Annotated[int, Field(ge=0, le=6)]
    calculation_version: Literal[1] = 1
    lines: tuple[ExpenseCopy, ...]


class VersionedProductionEstimate(ProductionEstimate):
    budget_version: Literal[2]
    budget: ArtifactBudgetSnapshot


class PieceCosts(BaseModel):
    material: float
    amortization: float
    maintenance: float
    electricity: float
    extra: float
    reprints: float
    production: float
    price_before_tax: float
    profit: float
    tax: float
    final_price: float


class BudgetAmounts(BaseModel):
    repeatable: DecimalText
    attempt_expenses: DecimalText
    lot_expenses: DecimalText
    piece_expenses: DecimalText
    failure_provision: DecimalText
    base_cost: DecimalText
    cost_per_piece: DecimalText
    price_before_tax: DecimalText
    commission: DecimalText
    margin: DecimalText
    tax: DecimalText
    final_price: DecimalText
    line_amounts: tuple[DecimalText, ...]


class BudgetPieceCosts(PieceCosts):
    budget: BudgetAmounts


class ArtifactBudgetPreviewRead(EditingBase):
    estimate: VersionedProductionEstimate
    costs: BudgetPieceCosts
    preview_hash: PreviewHash


class ArtifactCostingRead(EditingBase):
    currency: str
    pricing_defaults: PricingRates
    estimate: VersionedProductionEstimate | ProductionEstimate | None
    costs: BudgetPieceCosts | PieceCosts | None
    slicer_filament_cost: float | None
    multiple_filaments: bool
    other_estimate_file_ids: list[int]


class ProjectedCost(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    currency: str = Field(pattern="^[A-Z]{3}$")
    material: float | None = Field(ge=0)
    electricity: float | None = Field(ge=0)
    energy_kwh: float | None = Field(ge=0)
    machine: float | None = Field(default=None, ge=0)
    failure_allowance: float | None = Field(default=None, ge=0)
    total: float | None = Field(ge=0)


class JobCostRates(BaseModel):
    currency: str
    machine_per_hour: float
    material_per_kg: float | None
    slicer_seconds: int | None
    slicer_grams: float | None
    # The estimated electricity share of ``machine_per_hour`` and the price
    # of a kWh, so a run whose energy was measured is charged for what it
    # used instead. Absent from snapshots frozen before they were recorded.
    electricity_per_hour: float | None = None
    electricity_per_kwh: float | None = None
    power_watts: float | None = None
    stopped_seconds: int = Field(
        default=0, description="How long the print stood still while nobody watched."
    )
    last_seen_printing: datetime | None = Field(
        default=None, description="Before the printer came back without the print."
    )


class JobProductionCost(BaseModel):
    currency: str
    material: float | None
    machine: float | None
    total: float
    estimated: bool
