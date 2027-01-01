import type { CustomFieldType, SpoolSpecifications } from "@/types/inventory";

export function draftSpecifications(specs?: SpoolSpecifications, duplicate = false) {
  const types = new Map(Object.entries(specs?.extra_types ?? {}));
  return {
    product_id: specs?.product_id ?? "",
    diameter_mm: String(specs?.diameter_mm ?? ""),
    density_g_cm3: String(specs?.density_g_cm3 ?? ""),
    price: String(specs?.price ?? ""),
    purchased_on: specs?.purchased_on ?? "",
    opened_on: duplicate ? "" : (specs?.opened_on ?? ""),
    lot: specs?.lot ?? "",
    notes: specs?.notes ?? "",
    extra: Object.entries(specs?.extra ?? {}).map(([name, value], id) => ({
      name,
      value,
      id,
      kind: types.get(name) ?? ("text" as const),
    })),
  };
}

export type Draft = ReturnType<typeof draftSpecifications>;

export function serializeSpecifications(draft: Draft): SpoolSpecifications | null {
  const { extra, ...values } = draft;
  if (!extra.length && !Object.values(values).some((value) => value.trim())) return null;
  const types: Record<string, CustomFieldType> = Object.fromEntries(
    extra.flatMap(({ name, kind }) => (kind === "text" ? [] : [[name.trim(), kind]])),
  );
  const specs: SpoolSpecifications = {
    product_id: draft.product_id || null,
    diameter_mm: draft.diameter_mm ? Number(draft.diameter_mm) : null,
    density_g_cm3: draft.density_g_cm3 ? Number(draft.density_g_cm3) : null,
    price: draft.price ? Number(draft.price) : null,
    purchased_on: draft.purchased_on || null,
    opened_on: draft.opened_on || null,
    lot: draft.lot.trim() || null,
    notes: draft.notes.trim() || null,
    extra: Object.fromEntries(
      extra.map(({ name, value, kind }) => [
        name.trim(),
        kind === "number"
          ? value.replace(/^(-?)0+(?=[0-9])/, "$1").replace(/^(-?)\./, "$10.")
          : value.trim(),
      ]),
    ),
  };
  if (Object.keys(types).length) specs.extra_types = types;
  return specs;
}
