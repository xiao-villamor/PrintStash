import type { ExpenseCategory, ExpenseLine, ExpenseScope } from "@/types/expenses";
import type { ExpenseSelection, ExpenseCopy } from "@/types/expenses";
export type {
  ExpenseUsage,
  CatalogReference,
  ExpenseSelection,
  ExpenseCopy,
} from "@/types/expenses";
import type { EditingBase } from "@/types/editing";
import type {
  ArtifactBudgetDraft,
  ArtifactBudgetQuote,
  ArtifactBudgetWrite,
  ArtifactCostingRead,
} from "@/types/production-costing";
import { editHeaders, requireEditingReceipt } from "./editing";
import { getJson, jsonHeaders, requestApi, sendJson } from "./request";

export interface ExpenseTemplate {
  currency: string;
  scopes: ExpenseScope[];
  line: ExpenseLine;
  effective_from?: string;
}

export interface ExpenseRevision extends ExpenseTemplate {
  id: number;
  item_id: number;
  version: number;
  currency_exponent: number;
  effective_from: string;
  created_at: string;
  actor_id: number;
}

export interface ExpenseItem {
  id: number;
  version: number;
  archived_at: string | null;
  archived_by: number | null;
  revision: ExpenseRevision;
}

export type ExpenseItemUpdate =
  | { action: "revise"; version: number; template: ExpenseTemplate }
  | { action: "archive"; version: number };

export interface ExpensePeriodDraft {
  reference: string;
  currency: string;
  starts_at: string;
  ends_at: string;
  effective_at: string;
  lines: ExpenseSelection[];
}

export interface ExpensePeriod extends Omit<ExpensePeriodDraft, "lines"> {
  id: number;
  version: 1;
  currency_exponent: number;
  created_at: string;
  actor_id: number;
  calculation_version: number;
  lines: { position: number; expense: ExpenseCopy; amount: string }[];
  total: string;
}

interface Page<T> {
  items: T[];
  next_cursor: number | null;
}

const items = "/api/v1/expense-items";
const periods = "/api/v1/expense-periods";

function list<T>(
  path: string,
  cursor: number,
  filters: Record<string, string | undefined>,
  signal: AbortSignal,
) {
  const params = new URLSearchParams({ cursor: String(cursor) });
  for (const [key, value] of Object.entries(filters)) {
    if (value) params.set(key, value);
  }
  return getJson<Page<T>>(`${path}?${params}`, { signal });
}

export function listExpenseItems(
  cursor: number,
  filters: {
    q?: string;
    category?: ExpenseCategory;
    at: string;
    include_archived?: "true";
    upcoming?: "true";
  },
  signal: AbortSignal,
) {
  return list<ExpenseItem>(items, cursor, filters, signal);
}

export function readExpenseItem(id: number, signal: AbortSignal) {
  return getJson<ExpenseItem>(`${items}/${id}`, { signal });
}

export function listExpenseVersions(id: number, cursor: number, signal: AbortSignal) {
  return list<ExpenseRevision>(`${items}/${id}/versions`, cursor, {}, signal);
}

export function createExpenseItem(template: ExpenseTemplate, key: string) {
  return sendJson<ExpenseItem>(items, "POST", template, { "Idempotency-Key": key });
}

export function updateExpenseItem(id: number, update: ExpenseItemUpdate, key: string) {
  return sendJson<ExpenseItem>(`${items}/${id}`, "PATCH", update, { "Idempotency-Key": key });
}

export function listExpensePeriods(
  cursor: number,
  filters: { q?: string; currency?: string },
  signal: AbortSignal,
) {
  return list<ExpensePeriod>(periods, cursor, filters, signal);
}

export function postExpensePeriod(draft: ExpensePeriodDraft, key: string) {
  return sendJson<ExpensePeriod>(periods, "POST", draft, { "Idempotency-Key": key });
}

const costPath = (fileId: number) => `/api/v1/files/${fileId}/production-cost`;

export function previewArtifactBudget(
  fileId: number,
  draft: ArtifactBudgetDraft,
  signal: AbortSignal,
) {
  return requestApi<ArtifactBudgetQuote>(`${costPath(fileId)}/preview`, {
    method: "POST",
    headers: jsonHeaders(),
    body: JSON.stringify(draft),
    signal,
  });
}

export async function writeArtifactBudget(
  modelId: number,
  fileId: number,
  draft: ArtifactBudgetWrite,
  base: EditingBase,
) {
  const receipt = await sendJson<ArtifactCostingRead>(
    costPath(fileId),
    "PUT",
    draft,
    editHeaders("model", modelId, base),
  );
  requireEditingReceipt(receipt, base);
  return receipt;
}
