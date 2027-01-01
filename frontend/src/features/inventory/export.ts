import type { Spool } from "@/types/inventory";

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
] as const satisfies readonly (keyof Spool)[];

function cell(spool: Spool, key: (typeof columns)[number]) {
  const value = String(spool[key] ?? "");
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
