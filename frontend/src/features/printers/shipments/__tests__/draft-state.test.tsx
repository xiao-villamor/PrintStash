/** A shipment draft keeps the operator's edits when the stored draft moved underneath it. */
import { act, renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { ShipmentDraft } from "@/lib/api/shipments";
import { changedFields, useDraft } from "../draft-state";

const base: ShipmentDraft = {
  reference: "Order 12",
  currency: "EUR",
  items: [{ lot_id: 20, quantity: 2 }],
  lines: [{ kind: "fixed", label: "Box", category: "packaging", amount: "1.15" }],
};
/** What another session stored meanwhile: every field differs. */
const latest: ShipmentDraft = {
  reference: null,
  currency: "USD",
  items: [{ lot_id: 21, quantity: 5 }],
  lines: [],
};

describe("changedFields", () => {
  it("sends nothing for an untouched draft", () => {
    expect(changedFields(base, structuredClone(base))).toEqual({});
  });

  it("sends each edited field", () => {
    expect(changedFields(base, latest)).toEqual(latest);
  });
});

describe("useDraft", () => {
  it("starts an empty draft without a reference", () => {
    const { result } = renderHook(() => useDraft());

    expect(result.current.value).toEqual({ reference: null, currency: "", items: [], lines: [] });
  });

  it("takes the stored fields the operator has not edited", () => {
    const { result } = renderHook(() => useDraft(base));

    act(() => result.current.rebase(base, latest));

    expect(result.current.value).toEqual(latest);
  });

  it("keeps the operator's own edits over the stored ones", () => {
    const { result } = renderHook(() => useDraft(base));
    act(() => {
      result.current.setReference("  Order 12 bis ");
      result.current.setRows([{ lotId: 20, quantity: "3" }]);
      result.current.setLines([]);
    });

    act(() => result.current.rebase(base, { ...latest, lines: base.lines }));

    expect(result.current.value).toEqual({
      reference: "Order 12 bis",
      currency: "EUR",
      items: [{ lot_id: 20, quantity: 3 }],
      lines: [],
    });
  });
});
