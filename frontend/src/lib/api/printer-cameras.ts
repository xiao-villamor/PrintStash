import { expectOk, getJson, jsonHeaders, requestApi, sendJson } from "@/lib/api/request";
import type { CameraRole } from "@/types";

export type CameraKind =
  | "http_snapshot"
  | "mjpeg"
  | "moonraker_webcam"
  | "bambu_chamber"
  | "gateway";
export type CameraTranscode = "none" | "mjpeg" | "h264";
export type CameraHardware = "none" | "auto" | "vaapi" | "cuda" | "v4l2m2m" | "qsv";

export interface PrinterCamera {
  id: string;
  name: string;
  kind: CameraKind;
  enabled: boolean;
  is_primary: boolean;
  has_credential: boolean;
  can_live: boolean;
  transcode: CameraTranscode;
  hardware: CameraHardware;
  updated_at: string;
}

export interface CameraCatalog {
  printer_name: string;
  role: CameraRole | null;
  can_configure_source: boolean;
  gateway_configured: boolean;
  chamber_available: boolean;
  sources_enabled: boolean;
  photo_on_finish: boolean;
  cameras: PrinterCamera[];
}

export interface CameraCredential {
  mode: "basic" | "digest";
  username: string;
  password: string;
}

export interface CameraSource {
  kind: CameraKind;
  url?: string;
  credential?: CameraCredential | null;
  webcam_id?: string;
  transcode?: CameraTranscode;
  hardware?: CameraHardware;
}

type CameraMetadata = Pick<PrinterCamera, "name" | "enabled" | "is_primary">;
export type CameraUpdate = Partial<CameraMetadata & Omit<CameraSource, "kind" | "webcam_id">>;

export interface CameraFrame {
  blob: Blob;
  capturedAt: string;
}

const cameraPath = (printer: number) => `/api/v1/printers/${printer}/cameras`;
const permissionPath = (printer: number) => `/api/v1/printers/${printer}/camera-permissions`;

export async function listCameras(printer: number, signal?: AbortSignal) {
  const catalog = await getJson<CameraCatalog>(cameraPath(printer), { signal });
  if (!Array.isArray(catalog?.cameras)) throw new Error("Invalid camera catalog");
  return catalog;
}

async function cameraList<T>(path: string, signal?: AbortSignal): Promise<T[]> {
  const rows = await getJson<T[]>(path, { signal });
  if (!Array.isArray(rows)) throw new Error("Invalid camera list response");
  return rows;
}

export function listFleetCameraPrinters(signal?: AbortSignal) {
  return cameraList<number>("/api/v1/printer-camera-access", signal);
}

export function listAdvertisedCameras(printer: number, signal?: AbortSignal) {
  return cameraList<{ id: string; name: string }>(`${cameraPath(printer)}/advertised`, signal);
}

export function addCamera(printer: number, body: CameraSource & CameraMetadata) {
  return sendJson<PrinterCamera>(cameraPath(printer), "POST", body);
}

export function editCamera(printer: number, id: string, body: CameraUpdate) {
  return sendJson<PrinterCamera>(`${cameraPath(printer)}/${id}`, "PATCH", body);
}

export function removeCamera(printer: number, id: string) {
  return requestApi<void>(`${cameraPath(printer)}/${id}`, { method: "DELETE" });
}

export function setFinishPhoto(printer: number, enabled: boolean) {
  return sendJson<void>(`${cameraPath(printer)}/finish-photo`, "PUT", { enabled });
}

export function setCameraGrant(printer: number, user: number, role: CameraRole | null) {
  const path = `${permissionPath(printer)}/${user}`;
  if (role === null) return requestApi<void>(path, { method: "DELETE" });
  return sendJson<void>(path, "PUT", { role });
}

function fetchCameraFrame(path: string, options: RequestInit) {
  return requestApi<CameraFrame>(
    path,
    { ...options, cache: "no-store" },
    async (response, session) => {
      await expectOk(response, session);
      const capturedAt = response.headers.get("X-Captured-At");
      if (!capturedAt) throw new Error("Missing camera capture timestamp");
      const blob = await response.blob();
      session.assertCurrent();
      return { blob, capturedAt };
    },
  );
}

export function snapshotCamera(printer: number, id: string, signal: AbortSignal) {
  return fetchCameraFrame(`${cameraPath(printer)}/${id}/snapshot`, { signal });
}

export function testSavedCamera(printer: number, id: string, signal: AbortSignal) {
  return fetchCameraFrame(`${cameraPath(printer)}/${id}/test`, { method: "POST", signal });
}

export function testDraftCamera(printer: number, source: CameraSource, signal: AbortSignal) {
  return fetchCameraFrame(`${cameraPath(printer)}/test`, {
    method: "POST",
    body: JSON.stringify(source),
    headers: jsonHeaders(),
    signal,
  });
}

const HEADER_END = "\r\n\r\n";
const MAX_FRAME = 5 * 1024 * 1024;

/** The proxy always emits a bounded byte length and timestamp for each part. */
class CameraStreamReader {
  private remaining: Uint8Array<ArrayBufferLike> = new Uint8Array();
  private readonly decoder = new TextDecoder();

  constructor(private readonly reader: ReadableStreamDefaultReader<Uint8Array>) {}

  async nextFrame(): Promise<CameraFrame | null> {
    let header = "";
    while (!header.endsWith(HEADER_END)) {
      if (header.length >= 512) throw new Error("Invalid camera frame header");
      if (!(await this.fill())) {
        if (!header.trim()) return null;
        throw new Error("Incomplete camera frame header");
      }
      const byte = this.remaining.subarray(0, 1);
      header += this.decoder.decode(byte);
      this.remaining = this.remaining.subarray(1);
    }
    const length = Number(header.match(/\r\nContent-Length: (\d+)\r\n/)?.[1]);
    const capturedAt = header.match(/\r\nX-Captured-At: ([^\r]+)\r\n/)?.[1];
    if (!Number.isSafeInteger(length) || length < 1 || length > MAX_FRAME || !capturedAt) {
      throw new Error("Invalid camera frame");
    }
    const data = new Uint8Array(length);
    let offset = 0;
    while (offset < length) {
      if (!(await this.fill())) throw new Error("Incomplete camera frame");
      const take = Math.min(length - offset, this.remaining.byteLength);
      data.set(this.remaining.subarray(0, take), offset);
      this.remaining = this.remaining.subarray(take);
      offset += take;
    }
    return { blob: new Blob([data], { type: "image/jpeg" }), capturedAt };
  }

  private async fill() {
    while (this.remaining.byteLength === 0) {
      const result = await this.reader.read();
      if (result.done) return false;
      this.remaining = result.value;
    }
    return true;
  }
}

export function streamCamera(
  printer: number,
  id: string,
  signal: AbortSignal,
  receive: (frame: CameraFrame) => void,
) {
  return requestApi<void>(
    `${cameraPath(printer)}/${id}/live`,
    { signal, cache: "no-store" },
    async (response, session) => {
      await expectOk(response, session);
      if (!response.body) throw new Error("Missing camera stream");
      const reader = response.body.getReader();
      const stream = new CameraStreamReader(reader);
      try {
        for (let frame = await stream.nextFrame(); frame; frame = await stream.nextFrame()) {
          session.assertCurrent();
          receive(frame);
        }
      } finally {
        await reader.cancel().catch(() => undefined);
        reader.releaseLock();
      }
    },
  );
}
