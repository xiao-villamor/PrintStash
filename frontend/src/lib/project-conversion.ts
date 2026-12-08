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

/** `part.3mf` for Bambu Studio → `part (Bambu Studio).3mf`, as the server names it. */
export function convertedProjectFilename(originalFilename: string, target: ProjectSlicer): string {
  const dot = originalFilename.lastIndexOf(".");
  const stem = dot > 0 ? originalFilename.slice(0, dot) : originalFilename;
  return `${stem} (${SLICER_NAMES[target]}).3mf`;
}

/** Wait for the converted project and save it. */
export function downloadConvertedProject(
  fileId: number,
  originalFilename: string,
  target: ProjectSlicer,
  io: OnDemandDownload = {},
): Promise<DownloadOutcome> {
  return downloadOnDemand(
    `/api/v1/files/${fileId}/project-conversion`,
    convertedProjectFilename(originalFilename, target),
    uiText("The converted project is still being prepared. Try again in a few minutes."),
    io,
  );
}

export interface SlicerLink {
  url: string;
  /** The slicer the linked project was converted for, or null for the original. */
  converted_for: ProjectSlicer | null;
}

export type SlicerLinkOutcome =
  /** `waitedMs` is how long the conversion kept the link back; 0 when none was needed. */
  { ready: true; link: SlicerLink; waitedMs: number } | { ready: false; message: string };

export interface SlicerLinkRequest {
  fetch?: typeof getDerivedJson<SlicerLink>;
  wait?: (ms: number) => Promise<void>;
  /** Called once, when the server starts converting the project. */
  onPreparing?: () => void;
  now?: () => number;
}

/**
 * The link a slicer opens this Artifact from. Naming a slicer lets the server
 * convert a project the other slicer saved first. Rejects on any API error
 * other than a refusal.
 */
export async function slicerLink(
  fileId: number,
  slicer: ProjectSlicer | null,
  {
    fetch = getDerivedJson<SlicerLink>,
    wait = delay,
    onPreparing,
    now = () => performance.now(),
  }: SlicerLinkRequest = {},
): Promise<SlicerLinkOutcome> {
  let preparingSince: number | null = null;
  const query = slicer === null ? "" : `?slicer=${slicer}`;
  const path = `/api/v1/files/${fileId}/slicer-url${query}`;
  for (let poll = 0; poll < MAX_POLLS; poll += 1) {
    let response;
    try {
      response = await fetch(path);
    } catch (cause) {
      return { ready: false, message: refusalMessage(cause) };
    }
    if (response.ready) {
      const waitedMs = preparingSince === null ? 0 : now() - preparingSince;
      return { ready: true, link: response.value, waitedMs };
    }
    if (preparingSince === null) {
      preparingSince = now();
      onPreparing?.();
    }
    await wait(POLL_MS);
  }
  return {
    ready: false,
    message: uiText("The converted project is still being prepared. Try again in a few minutes."),
  };
}
