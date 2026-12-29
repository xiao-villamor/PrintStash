import type { PrinterLight, PrintObjects, SpeedProfile } from "@/types/printers";
import { jsonHeaders, requestApi, type GetJsonOptions } from "./request";

type Control =
  | { path: "light"; body: { light: PrinterLight; on: boolean } }
  | { path: "speed-profile"; body: { profile: SpeedProfile } }
  | { path: "objects/skip"; body: SkippedObject };

/** An object and the run of the file in which the person saw it. */
export type SkippedObject = { name: string } & Pick<PrintObjects, "filename" | "started_at">;

function command(id: number, { path, body }: Control): Promise<void> {
  return requestApi(`/api/v1/printers/${id}/${path}`, {
    method: "POST",
    headers: jsonHeaders(),
    body: JSON.stringify(body),
  });
}

export function setPrinterLight(id: number, light: PrinterLight, on: boolean): Promise<void> {
  return command(id, { path: "light", body: { light, on } });
}

export function setPrinterSpeedProfile(id: number, profile: SpeedProfile): Promise<void> {
  return command(id, { path: "speed-profile", body: { profile } });
}

export function getPrintObjects(id: number, options?: GetJsonOptions): Promise<PrintObjects> {
  return requestApi(`/api/v1/printers/${id}/objects`, { signal: options?.signal });
}

export function skipPrintObject(id: number, body: SkippedObject): Promise<void> {
  return command(id, { path: "objects/skip", body });
}
