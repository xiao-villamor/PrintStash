import type { ExpenseCopy, ExpenseSelection } from "./expenses";
import type { EditingBase } from "./editing";

export interface PrinterExpenses {
  acquisition_cost: number;
  lifetime_hours: number;
  lifetime_maintenance: number;
  power_watts: number;
  electricity_per_kwh: number;
  extra_per_hour: number;
  failure_rate_percent: number;
}

export interface PricingRates {
  margin_percent: number;
  tax_percent: number;
}

export interface PricingTemplate extends PricingRates {
  id: string;
  name: string;
}

export interface CostedMaterial {
  name: string;
  grams: number;
  cost_per_kg: number;
  spool_id: number | null;
}

export interface ProductionInputs {
  pieces: number;
  print_minutes: number;
  materials: CostedMaterial[];
  printer: { name: string; expenses: PrinterExpenses } | null;
  pricing: PricingRates;
}

export interface ProductionEstimate extends ProductionInputs {
  currency: string;
}

type ArtifactBudgetSnapshot = {
  commission_rate: string;
  currency_exponent: number;
  calculation_version: 1;
  lines: ExpenseCopy[];
};

export type VersionedProductionEstimate = ProductionEstimate & {
  budget_version: 2;
  budget: ArtifactBudgetSnapshot;
};

export interface ArtifactBudgetDraft {
  budget_version: 2;
  estimate: ProductionInputs;
  budget: { commission_rate: string; lines: ExpenseSelection[] };
}

export type ArtifactBudgetWrite =
  | (ArtifactBudgetDraft & { preview_hash: string })
  | { budget_version: 2; estimate: null };

export interface ArtifactBudgetQuote extends EditingBase {
  estimate: VersionedProductionEstimate;
  costs: PieceCosts & { budget: BudgetAmounts };
  preview_hash: string;
}

export interface BudgetAmounts {
  repeatable: string;
  attempt_expenses: string;
  lot_expenses: string;
  piece_expenses: string;
  failure_provision: string;
  base_cost: string;
  cost_per_piece: string;
  price_before_tax: string;
  commission: string;
  margin: string;
  tax: string;
  final_price: string;
  line_amounts: string[];
}

export interface PieceCosts {
  material: number;
  amortization: number;
  maintenance: number;
  electricity: number;
  extra: number;
  reprints: number;
  production: number;
  price_before_tax: number;
  profit: number;
  tax: number;
  final_price: number;
  budget?: BudgetAmounts;
}

export interface ArtifactCostingRead extends EditingBase {
  currency: string;
  pricing_defaults: PricingRates;
  estimate: ProductionEstimate | VersionedProductionEstimate | null;
  costs: PieceCosts | null;
  slicer_filament_cost?: number | null;
  multiple_filaments?: boolean;
  other_estimate_file_ids?: number[];
}

export interface JobProductionCost {
  currency: string;
  material: number | null;
  machine: number | null;
  total: number;
  estimated: boolean;
}
