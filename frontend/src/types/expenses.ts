export type ExpenseCategory =
  | "consumable"
  | "hardware"
  | "labor"
  | "licensing"
  | "packaging"
  | "shipping"
  | "overhead"
  | "commission"
  | "custom";

export type ExpenseScope = "attempt" | "piece" | "lot" | "shipment" | "period";

export type ExpenseLine = { category: ExpenseCategory; label: string } & (
  | { kind: "fixed"; amount: string }
  | { kind: "unit"; quantity: string; unit: string; indivisible: boolean; unit_price: string }
  | { kind: "duration"; minutes: string; hourly_rate: string }
  | { kind: "percentage"; rate: string; base_amount: string }
);

export type ExpenseUsage =
  | { kind: "unit"; quantity: string }
  | { kind: "duration"; minutes: string }
  | { kind: "percentage"; base_amount: string };

type ExpenseContext = {
  scope: ExpenseScope;
  note?: string | null;
  external_reference?: string | null;
};

export type CatalogReference = ExpenseContext & {
  source: "catalog";
  item_id: number;
  version: number;
};

export type ExpenseSelection =
  | (ExpenseContext & { source: "manual"; line: ExpenseLine })
  | (CatalogReference & { usage?: ExpenseUsage });

export type ExpenseCopy = ExpenseContext & {
  currency: string;
  effective_at: string;
  actor_id: number;
  line: ExpenseLine;
} & ({ source: "manual" } | CatalogReference);
