import { keepPreviousData, queryOptions, useQuery } from "@tanstack/react-query";
import { useEffect, useState, useSyncExternalStore } from "react";

import {
  createMultipartExport,
  getMultipartExportOptions,
  planMultipartExport,
} from "@/lib/api/multipart-exports";
import { type BedSize, getBedSize } from "@/lib/bed-size";
import { parseDecimalInput } from "@/lib/format";
import { usePrinters } from "@/lib/queries";
import { queryKeys } from "@/lib/query-client";
import {
  followJob,
  multipartExportTitle,
  startImportJobSync,
  subscribeTasks,
  taskForJob,
  type TaskItem,
} from "@/lib/task-center";
import type { ExportLayoutRequest, ExportPartRead } from "@/types/multipart-exports";

export const MAX_QUANTITY = 1000;
export const BED_RANGE = { min: 10, max: 5000 } as const;
export const SPACING_RANGE = { min: 0, max: 100 } as const;
const BED_STORAGE_KEY = "printstash:multipart-export-bed:v1";
const PLAN_DELAY_MS = 250;

export interface PartChoice {
  included: boolean;
  fileId: number;
  quantity: string;
}
export type PartChoices = ReadonlyMap<number, PartChoice>;

export interface BedDraft {
  printerId: number | null;
  width: string;
  depth: string;
  spacing: string;
}

export interface KnownBed {
  printerId: number;
  name: string;
  size: BedSize;
}

export type DraftProblem = "no_parts" | "quantity" | "bed";

const EMPTY_BED: BedDraft = { printerId: null, width: "", depth: "", spacing: "4" };

export function initialChoices(parts: readonly ExportPartRead[]): PartChoices {
  return new Map(
    parts.flatMap((part) => {
      const [suggested] = part.files;
      return suggested
        ? [
            [
              part.id,
              { included: true, fileId: suggested.id, quantity: String(part.quantity) },
            ] as const,
          ]
        : [];
    }),
  );
}

export function parseQuantity(text: string): number | null {
  if (!/^\d{1,4}$/.test(text.trim())) return null;
  const quantity = Number(text);
  return quantity >= 1 && quantity <= MAX_QUANTITY ? quantity : null;
}

export function parseLength(text: string, range: { min: number; max: number }): number | null {
  const value = parseDecimalInput(text);
  return value !== null && value >= range.min && value <= range.max ? value : null;
}

export function layoutRequest(
  choices: PartChoices,
  bed: BedDraft,
): { request: ExportLayoutRequest } | { problem: DraftProblem } {
  const parts: ExportLayoutRequest["parts"] = [];
  for (const [partId, choice] of choices) {
    if (!choice.included) continue;
    const quantity = parseQuantity(choice.quantity);
    if (quantity === null) return { problem: "quantity" };
    parts.push({ part_id: partId, file_id: choice.fileId, quantity });
  }
  if (parts.length === 0) return { problem: "no_parts" };
  const width = parseLength(bed.width, BED_RANGE);
  const depth = parseLength(bed.depth, BED_RANGE);
  const spacing = parseLength(bed.spacing, SPACING_RANGE);
  if (width === null || depth === null || spacing === null) return { problem: "bed" };
  return { request: { parts, bed_width_mm: width, bed_depth_mm: depth, spacing_mm: spacing } };
}

export function bedOfPrinter(known: KnownBed, spacing: string): BedDraft {
  return {
    printerId: known.printerId,
    width: String(known.size.x),
    depth: String(known.size.y),
    spacing,
  };
}

function readBed(): BedDraft | null {
  try {
    const saved: Partial<BedDraft> | null = JSON.parse(
      globalThis.localStorage.getItem(BED_STORAGE_KEY) ?? "null",
    );
    if (!saved) return null;
    const { width = "", depth = "", spacing = "", printerId = null } = saved;
    const usable =
      parseLength(width, BED_RANGE) !== null &&
      parseLength(depth, BED_RANGE) !== null &&
      parseLength(spacing, SPACING_RANGE) !== null;
    return usable ? { printerId, width, depth, spacing } : null;
  } catch {
    return null;
  }
}

function rememberBed(bed: BedDraft): void {
  try {
    globalThis.localStorage.setItem(BED_STORAGE_KEY, JSON.stringify(bed));
  } catch {}
}

/** The bed being edited: what was typed, else the last one used, else a known printer. */
export function useBedDraft() {
  const { data: printers = [] } = usePrinters();
  const known = printers
    .flatMap((printer) => {
      const size = getBedSize(printer.model_name ?? printer.detected_model);
      return size
        ? [{ printerId: printer.id, name: printer.name, size, preferred: printer.is_default }]
        : [];
    })
    .sort((a, b) => Number(b.preferred) - Number(a.preferred));
  const [remembered] = useState(readBed);
  const [edited, setEdited] = useState<BedDraft | null>(null);
  const [first] = known;
  const bed = edited ?? remembered ?? (first ? bedOfPrinter(first, EMPTY_BED.spacing) : EMPTY_BED);
  return { bed, setBed: setEdited, known };
}

export function exportOptionsQuery(id: number) {
  return queryOptions({
    queryKey: [...queryKeys.multipartModel(id), "export"] as const,
    queryFn: ({ signal }) => getMultipartExportOptions(id, { signal }),
    staleTime: 0,
    gcTime: 0,
    retry: false,
  });
}

export function useExportOptions(id: number) {
  return useQuery(exportOptionsQuery(id));
}

function pause(signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(resolve, PLAN_DELAY_MS);
    signal.addEventListener("abort", () => {
      clearTimeout(timer);
      reject(signal.reason);
    });
  });
}

/** How the selection fits the bed. Edits made in quick succession send one request. */
export function useExportPlan(id: number, request: ExportLayoutRequest | null) {
  return useQuery({
    queryKey: [...queryKeys.multipartModel(id), "export-plan", request] as const,
    queryFn: async ({ signal }) => {
      if (request === null) throw new Error("An export plan needs a selection");
      await pause(signal);
      return planMultipartExport(id, request, signal);
    },
    enabled: request !== null,
    placeholderData: request === null ? undefined : keepPreviousData,
    gcTime: 0,
    retry: false,
  });
}

export async function startExport(
  set: { id: number; name: string },
  layout: ExportLayoutRequest,
  bed: BedDraft,
): Promise<string> {
  const accepted = await createMultipartExport(set.id, layout);
  rememberBed(bed);
  followJob(accepted.job_id, multipartExportTitle(set.name));
  return accepted.job_id;
}

export function useExportTask(jobId: string): TaskItem | undefined {
  useEffect(() => startImportJobSync(), []);
  return useSyncExternalStore(subscribeTasks, () => taskForJob(jobId));
}
