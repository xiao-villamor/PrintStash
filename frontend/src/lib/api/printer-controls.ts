import type { PrinterLight, SpeedProfile } from "@/types/printers";
import { jsonHeaders, requestApi } from "./request";

type Control =
  | { path: "light"; body: { light: PrinterLight; on: boolean } }
  | { path: "speed-profile"; body: { profile: SpeedProfile } };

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
