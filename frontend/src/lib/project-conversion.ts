/**
 * OrcaSlicer and Bambu Studio projects converted for the other slicer.
 *
 * The server knows which slicer saved a project (its project profile) and
 * converts it in a background Job on first request: as a download, or when
 * "Open in slicer" names the other slicer. Both wait for the conversion the
 * way a compact 3MF download does.
 */
import { getDerivedJson } from "@/lib/api/request";
import { uiText } from "@/lib/locale";
import {
  delay,
  downloadOnDemand,
  MAX_POLLS,
  POLL_MS,
  refusalMessage,
  type DownloadOutcome,
  type OnDemandDownload,
} from "@/lib/on-demand-download";

/** The slicers whose projects PrintStash converts, as the API names them. */
export type ProjectSlicer = "bambu_studio" | "orca_slicer";

/** Each slicer's project converts to the other one's. */
export const CONVERSION_TARGET = {
  orca_slicer: "bambu_studio",
  bambu_studio: "orca_slicer",
} as const satisfies Record<ProjectSlicer, ProjectSlicer>;

export const SLICER_NAMES = {
  bambu_studio: "Bambu Studio",
  orca_slicer: "OrcaSlicer",
} as const satisfies Record<ProjectSlicer, string>;

export interface ConversionProperty {
  scope: "member" | "project_setting" | "model_setting" | "painting";
  member: string;
  key: string;
  status: "preserved" | "translated" | "lost" | "refused" | "unverified";
  note?: "preset_resolution" | "source_baseline" | "fork_specific" | "target_drops_setting";
  source_value?: SettingValue;
  target_value?: SettingValue;
}

/** Values from the source project are kept as JSON in the fidelity report. */
export type SettingValue =
  | string
  | number
  | boolean
  | null
  | SettingValue[]
  | { [key: string]: SettingValue };

export interface ConversionReview {
  target: ProjectSlicer;
  digest: string;
  report: { direction: string; properties: ConversionProperty[] };
}

export function convertedProjectFilename(originalFilename: string, target: ProjectSlicer): string {
  const dot = originalFilename.lastIndexOf(".");
  const stem = dot > 0 ? originalFilename.slice(0, dot) : originalFilename;
  return `${stem} (Converted for ${SLICER_NAMES[target]}).3mf`;
}

export async function prepareConversionReview(fileId: number) {
  return waitForConversion(
    `/api/v1/files/${fileId}/project-conversion?report=true`,
    getDerivedJson<ConversionReview>,
    delay,
  );
}

export function downloadConvertedProject(
  fileId: number,
  originalFilename: string,
  review: ConversionReview,
  io: OnDemandDownload = {},
): Promise<DownloadOutcome> {
  const query = new URLSearchParams({ acknowledged_report: review.digest });
  return downloadOnDemand(
    `/api/v1/files/${fileId}/project-conversion?${query}`,
    convertedProjectFilename(originalFilename, review.target),
    stillPreparing(),
    io,
  );
}

export interface SlicerLink {
  url: string;
  /** The slicer the linked project was converted for, or null for the original. */
  converted_for: ProjectSlicer | null;
}

type SlicerAnswer = SlicerLink | ConversionReview;
type Preparation<T> = { ready: true; value: T } | { ready: false; message: string };

export type SlicerLinkOutcome =
  | { ready: true; link: SlicerLink; waitedMs: number }
  | { ready: true; review: ConversionReview }
  | { ready: false; message: string };

export interface SlicerLinkRequest {
  fetch?: typeof getDerivedJson<SlicerAnswer>;
  wait?: (ms: number) => Promise<void>;
  onPreparing?: () => void;
  now?: () => number;
  acknowledgedReport?: string;
}

function stillPreparing() {
  return uiText("The converted project is still being prepared. Try again in a few minutes.");
}

async function waitForConversion<T>(
  path: string,
  fetch: typeof getDerivedJson<T>,
  wait: (ms: number) => Promise<void>,
  onPreparing?: () => void,
): Promise<Preparation<T>> {
  for (let poll = 0; poll < MAX_POLLS; poll += 1) {
    try {
      const response = await fetch(path);
      if (response.ready) return response;
    } catch (cause) {
      return { ready: false, message: refusalMessage(cause) };
    }
    if (poll === 0) onPreparing?.();
    await wait(POLL_MS);
  }
  return { ready: false, message: stillPreparing() };
}

/** A same-slicer link or the review required before a converted handoff. */
export async function slicerLink(
  fileId: number,
  slicer: ProjectSlicer | null,
  {
    fetch = getDerivedJson<SlicerAnswer>,
    wait = delay,
    onPreparing,
    now = () => performance.now(),
    acknowledgedReport,
  }: SlicerLinkRequest = {},
): Promise<SlicerLinkOutcome> {
  let preparingSince: number | null = null;
  const query = new URLSearchParams();
  if (slicer !== null) query.set("slicer", slicer);
  if (acknowledgedReport !== undefined) query.set("acknowledged_report", acknowledgedReport);
  const path = `/api/v1/files/${fileId}/slicer-url${query.size ? `?${query}` : ""}`;
  const result = await waitForConversion(path, fetch, wait, () => {
    preparingSince = now();
    onPreparing?.();
  });
  if (!result.ready) return result;
  if ("report" in result.value) return { ready: true, review: result.value };
  const waitedMs = preparingSince === null ? 0 : now() - preparingSince;
  return { ready: true, link: result.value, waitedMs };
}
