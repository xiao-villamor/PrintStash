import type { CardFileRead, CardFolder, PrinterFileRead } from "@/types/printers";
import { downloadAuthenticatedFile, requestApi, type GetJsonOptions } from "./request";

function cardFile(id: number, folder: CardFolder, name: string, part = "") {
  return `/api/v1/printers/${id}/card/${folder}${part}?${new URLSearchParams({ name })}`;
}

export const CARD_LISTING_LIMIT = 1000;

export function listCardFolder(
  id: number,
  folder: CardFolder,
  options?: GetJsonOptions,
): Promise<CardFileRead[]> {
  return requestApi(`/api/v1/printers/${id}/card/${folder}?limit=${CARD_LISTING_LIMIT}`, {
    signal: options?.signal,
  });
}

export async function deleteCardFile(
  id: number,
  folder: CardFolder,
  file: Pick<CardFileRead, "name" | "delete_etag">,
): Promise<void> {
  if (!/^"[^"\s]+"$/.test(file.delete_etag)) throw new Error("Invalid card file ETag");
  await requestApi(cardFile(id, folder, file.name), {
    method: "DELETE",
    headers: { "If-Match": file.delete_etag },
  });
}

export function downloadCardFile(id: number, folder: CardFolder, name: string): Promise<void> {
  return downloadAuthenticatedFile(cardFile(id, folder, name, "/content"), name);
}

export function downloadPrinterFile(
  file: Pick<PrinterFileRead, "id" | "printer_id" | "remote_filename">,
): Promise<void> {
  return downloadAuthenticatedFile(
    `/api/v1/printers/${file.printer_id}/files/${file.id}/content`,
    file.remote_filename.split("/").at(-1),
  );
}

export type Recording = { token: string; name: string; state: "saving" | "ready" | "failed" };

export function printRecording(printer: number, job: number) {
  const path = `/api/v1/printers/${printer}/jobs/${job}/timelapse`;
  return {
    read: (signal: AbortSignal) => requestApi<Recording | null>(path, { signal }),
    save: (file: CardFileRead) =>
      requestApi<Recording>(path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(file),
      }),
    remove: (token: string) => requestApi<void>(`${path}/${token}`, { method: "DELETE" }),
    download: (video: Recording) => downloadAuthenticatedFile(`${path}/${video.token}`, video.name),
  };
}
