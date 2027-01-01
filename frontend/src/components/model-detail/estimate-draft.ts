import { useState } from "react";
import type { GcodePlateMetadata } from "@/lib/api/plates";
import { uiText } from "@/lib/locale";
import type { FileRead } from "@/types";
import type { ArtifactCostingRead, ProductionInputs } from "@/types/production-costing";

export type PlateCostInput = {
  fileId: number;
  number: number;
  metadata: GcodePlateMetadata;
};

export type MaterialDraft = {
  key: number;
  name: string;
  grams: string;
  rate: string | null;
  spoolId: number | null;
};
export type Draft = {
  pieces: string;
  minutes: string;
  materials: MaterialDraft[];
  printer: ProductionInputs["printer"] | undefined;
};

export function blankMaterial(key: number): MaterialDraft {
  return { key, name: "", grams: "", rate: "", spoolId: null };
}

/** The estimate a new draft starts from when the file itself carries one. */
export type DefaultEstimate = {
  time: number | null;
  grams: number | null;
  plateMetadata: GcodePlateMetadata[];
};

function makeDraft(
  file: FileRead,
  row: ArtifactCostingRead,
  plate: PlateCostInput | undefined,
  fileEstimate: DefaultEstimate | null,
): Draft {
  const saved = row.estimate;
  if (saved) {
    return {
      pieces: String(saved.pieces),
      minutes: String(saved.print_minutes),
      materials: saved.materials.map((line, key) => ({
        key,
        name: line.name,
        grams: String(line.grams),
        rate: String(line.cost_per_kg),
        spoolId: line.spool_id,
      })),
      printer: saved.printer,
    };
  }
  const metadata = plate?.metadata ?? fileEstimate?.plateMetadata[0] ?? file.metadata;
  const grams = plate
    ? plate.metadata.filament_weight_g
    : fileEstimate
      ? fileEstimate.grams
      : metadata?.filament_weight_g;
  const time = plate
    ? plate.metadata.estimated_time_s
    : fileEstimate
      ? fileEstimate.time
      : metadata?.estimated_time_s;
  return {
    pieces: "1",
    minutes: time == null ? "" : String(Math.round((time / 60) * 100) / 100),
    materials: [
      {
        ...blankMaterial(0),
        name:
          row.multiple_filaments || ((fileEstimate?.plateMetadata.length ?? 0) > 1 && !plate)
            ? uiText("Filament")
            : [metadata?.material_brand, metadata?.material_type].filter(Boolean).join(" ") ||
              (grams == null ? "" : uiText("Filament")),
        rate: null,
        grams: grams == null ? "" : String(grams),
      },
    ],
    printer: undefined,
  };
}

function fillUntouched(draft: Draft, before: Draft, analysed: Draft): Draft {
  return {
    ...draft,
    minutes: draft.minutes === before.minutes ? analysed.minutes : draft.minutes,
    materials: draft.materials.map((line) => {
      const blank = before.materials.find(({ key }) => key === line.key);
      const read = analysed.materials.find(({ key }) => key === line.key);
      if (!blank || !read) return line;
      return {
        ...line,
        name: line.name === blank.name ? read.name : line.name,
        grams: line.grams === blank.grams ? read.grams : line.grams,
      };
    }),
  };
}

export function useEstimateDraft(
  file: FileRead,
  row: ArtifactCostingRead,
  plate: PlateCostInput | undefined,
  fileEstimate: DefaultEstimate | null,
) {
  const [initialDraft, setInitialDraft] = useState(() => makeDraft(file, row, plate, fileEstimate));
  const [draft, setDraft] = useState(initialDraft);
  const [nextKey, setNextKey] = useState(draft.materials.length);
  const [estimateRead, setEstimateRead] = useState(fileEstimate !== null);
  if (!estimateRead && fileEstimate !== null) {
    setEstimateRead(true);
    const analysed = makeDraft(file, row, plate, fileEstimate);
    setInitialDraft(analysed);
    setDraft(draft === initialDraft ? analysed : fillUntouched(draft, initialDraft, analysed));
  }
  return { initialDraft, draft, setDraft, nextKey, setNextKey };
}
