import type { PrintablePage, PrintableParams } from "@/types/printable";
import { modelListSearch } from "./models";
import { getJson, type GetJsonOptions } from "./request";

export function listPrintable(
  { ready, group, sort, ...filters }: PrintableParams,
  cursor: string | null,
  options?: GetJsonOptions,
): Promise<PrintablePage> {
  const search = modelListSearch(filters);
  search.set("group", group);
  search.set("sort", sort);
  if (ready.printer_id !== null) search.set("ready_printer_id", String(ready.printer_id));
  if (ready.within_s !== null) search.set("ready_within_s", String(ready.within_s));
  if (cursor) search.set("cursor", cursor);
  return getJson<PrintablePage>(`/api/v1/models/browse/printable?${search}`, options);
}
