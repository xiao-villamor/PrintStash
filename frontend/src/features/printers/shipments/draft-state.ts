import { useState } from "react";
import type { ShipmentDraft } from "@/lib/api/shipments";
import type { ExpenseLine } from "../expense-lines";

type DraftRow = { lotId: number; quantity: string; label?: string };

function draftRows(items: ShipmentDraft["items"]): DraftRow[] {
  return items.map((item) => ({ lotId: item.lot_id, quantity: String(item.quantity) }));
}

export function changedFields(base: ShipmentDraft, draft: ShipmentDraft): Partial<ShipmentDraft> {
  const change: Partial<ShipmentDraft> = {};
  if (base.reference !== draft.reference) change.reference = draft.reference;
  if (base.currency !== draft.currency) change.currency = draft.currency;
  if (JSON.stringify(base.items) !== JSON.stringify(draft.items)) change.items = draft.items;
  if (JSON.stringify(base.lines) !== JSON.stringify(draft.lines)) change.lines = draft.lines;
  return change;
}

export function useDraft(initial?: ShipmentDraft) {
  const [reference, setReference] = useState(initial?.reference ?? "");
  const [currency, setCurrency] = useState(initial?.currency ?? "");
  const [lines, setLines] = useState<ExpenseLine[]>(initial?.lines ?? []);
  const [rows, setRows] = useState<DraftRow[]>(() => draftRows(initial?.items ?? []));
  const value: ShipmentDraft = {
    reference: reference.trim() || null,
    currency,
    lines,
    items: rows.map((row) => ({ lot_id: row.lotId, quantity: Number(row.quantity) })),
  };
  function rebase(base: ShipmentDraft, latest: ShipmentDraft) {
    const change = changedFields(base, value);
    if (change.reference === undefined) setReference(latest.reference ?? "");
    if (change.items === undefined) {
      setRows(draftRows(latest.items));
      setCurrency(latest.currency);
    }
    if (change.lines === undefined) setLines(latest.lines);
  }

  return {
    reference,
    setReference,
    currency,
    setCurrency,
    lines,
    setLines,
    rows,
    setRows,
    value,
    rebase,
  };
}

// LAN installations served over HTTP do not have crypto.randomUUID.
export function shipmentKey() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) =>
    byte.toString(16).padStart(2, "0"),
  ).join("");
}
