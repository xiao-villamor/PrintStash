import type { Spool, SpoolSpecifications } from "@/types/inventory";

const columns = [
  "id",
  "label_ref",
  "name",
  "material",
  "vendor",
  "color_hex",
  "location",
  "initial_g",
  "remaining_g",
  "tare_g",
  "archived",
  "remaining_m",
  "product_id",
  "diameter_mm",
  "density_g_cm3",
  "price",
  "purchased_on",
  "opened_on",
  "lot",
  "notes",
  "extra",
  "extra_types",
] as const satisfies readonly (keyof (Spool & SpoolSpecifications))[];

function cell(spool: Spool, key: (typeof columns)[number]) {
  const row = { ...spool, ...spool.specifications };
  const value =
    (key === "extra" || key === "extra_types") && row[key]
      ? JSON.stringify(row[key])
      : String(row[key] ?? "");
  if (key === "id" || key === "archived" || key.endsWith("_g")) return value;
  const safe = /^\s*[=+@-]/u.test(value) ? "'" + value : value;
  return '"' + safe.replaceAll('"', '""') + '"';
}

export function inventoryCsv(spools: readonly Spool[]) {
  return (
    [
      columns.join(","),
      ...spools.map((spool) => columns.map((key) => cell(spool, key)).join(",")),
    ].join("\r\n") + "\r\n"
  );
}

export function exportInventory(spools: readonly Spool[]) {
  const link = document.createElement("a");
  const url = URL.createObjectURL(
    new Blob(["\uFEFF", inventoryCsv(spools)], { type: "text/csv;charset=utf-8" }),
  );
  link.href = url;
  link.download = "printstash-spools.csv";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
