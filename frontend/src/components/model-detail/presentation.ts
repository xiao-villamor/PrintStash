import { uiText, knownUiText } from "@/lib/locale";
/**
 * Presentation maps and derived-row builders shared by the model-detail tabs.
 */

import {
  FilePlate,
  FileRead,
  FileRevisionStatus,
  MetadataRead,
  type ModelRead,
  PrintJobState,
} from "@/types";
import {
  formatCost,
  formatDuration,
  formatGrams,
  formatMillimeters,
  formatNumber,
  formatPercent,
  formatTemperature,
} from "@/lib/format";
import { MetadataPreferences } from "@/lib/metadata-preferences";

export type TabKey =
  | "overview"
  | "source"
  | "settings"
  | "costing"
  | "revisions"
  | "files"
  | "documentation"
  | "history"
  | "similar";

// URLs keep their existing tab keys. Secondary destinations live within their parent tab.
export const DETAIL_SECTIONS = [
  "overview",
  "files",
  "documentation",
  "revisions",
  "settings",
  "costing",
  "history",
  "source",
  "similar",
] as const satisfies readonly TabKey[];

export function modelDetailSectionLabel(section: TabKey) {
  switch (section) {
    case "overview":
      return uiText("Overview");
    case "files":
      return uiText("Files");
    case "documentation":
      return uiText("modelDetail.documentation");
    case "revisions":
      return uiText("modelDetail.print");
    case "history":
      return uiText("modelDetail.activity");
    case "settings":
      return uiText("Print settings");
    case "costing":
      return uiText("Cost estimate");
    case "source":
      return uiText("Source and license");
    case "similar":
      return uiText("similarity.tab");
  }
}

export function modelDetailParent(section: TabKey) {
  switch (section) {
    case "settings":
    case "costing":
      return "revisions";
    case "source":
    case "similar":
      return "overview";
    default:
      return section;
  }
}

const PROVIDER_NAMES = new Map([
  ["makerworld", "MakerWorld"],
  ["printables", "Printables"],
  ["thingiverse", "Thingiverse"],
  ["thangs", "Thangs"],
  ["cults3d", "Cults3D"],
]);

export function sourceProviderName(provider: string) {
  return PROVIDER_NAMES.get(provider) ?? provider;
}

export function normalizeRecommendedGcodeFiles<
  T extends Pick<FileRead, "id" | "file_type" | "version" | "is_recommended">,
>(files: T[]): T[] {
  const winner = files
    .filter((file) => file.file_type === "gcode" && file.is_recommended)
    .sort((a, b) => b.version - a.version)[0];
  if (!winner) return files;
  return files.map((file) =>
    file.file_type === "gcode" && file.is_recommended && file.id !== winner.id
      ? { ...file, is_recommended: false }
      : file,
  );
}

const REVISION_STATUS_LABELS = {
  known_good: "Known good",
  needs_test: "Needs test",
  failed: "Failed",
  archived: "Archived",
} satisfies Record<FileRevisionStatus, string>;

export function revisionStatusClass(status: FileRevisionStatus | null): string {
  switch (status) {
    case "known_good":
      return "bg-success/15 text-success border-success/30";
    case "needs_test":
      return "bg-warning/15 text-warning border-warning/30";
    case "failed":
      return "border-destructive/30 bg-destructive/10 text-destructive";
    case "archived":
      return "border-border bg-muted text-muted-foreground";
    default:
      return "border-border bg-muted text-muted-foreground";
  }
}

export function slicerDisplayName(meta: MetadataRead | null | undefined) {
  const name = meta?.slicer_name?.trim();
  const version = meta?.slicer_version?.trim();
  if (!name || !version) return name || version || null;
  return version.toLowerCase().startsWith(name.toLowerCase()) ? version : `${name} ${version}`;
}

export function revisionStatusLabel(status: FileRevisionStatus | null): string {
  return knownUiText(status ? REVISION_STATUS_LABELS[status] : "Unmarked");
}

export function headerStatusLabel(status: FileRevisionStatus | null): string {
  return status === "known_good" ? uiText("Printed OK") : revisionStatusLabel(status);
}

export type PrintJobTone = "success" | "error" | "progress";

export const PRINT_JOB_PRESENTATION = {
  queued: {
    get label() {
      return uiText("Queued");
    },
    tone: "progress",
  },
  uploading: {
    get label() {
      return uiText("Uploading");
    },
    tone: "progress",
  },
  started: {
    get label() {
      return uiText("Started");
    },
    tone: "progress",
  },
  printing: {
    get label() {
      return uiText("Printing");
    },
    tone: "progress",
  },
  paused: {
    get label() {
      return uiText("Paused");
    },
    tone: "progress",
  },
  completed: {
    get label() {
      return uiText("Success");
    },
    tone: "success",
  },
  cancelled: {
    get label() {
      return uiText("Cancelled");
    },
    tone: "error",
  },
  failed: {
    get label() {
      return uiText("Failed");
    },
    tone: "error",
  },
} satisfies Record<PrintJobState, { label: string; tone: PrintJobTone }>;

export function printJobToneClass(tone: PrintJobTone): string {
  switch (tone) {
    case "success":
      return "bg-success/15 text-success border-success/30";
    case "error":
      return "border-destructive/30 bg-destructive/10 text-destructive";
    default:
      return "bg-warning/15 text-warning border-warning/30";
  }
}

export type PrintSettingRow = {
  label: string;
  value: string;
  chip?: boolean;
  highlight?: boolean;
};

export function buildPrintSettingRows(
  meta: MetadataRead | null | undefined,
  preferences: MetadataPreferences,
): PrintSettingRow[] {
  const rows: PrintSettingRow[] = [];

  if (preferences.printer_profile) {
    rows.push({
      get label() {
        return uiText("PRINTER PROFILE");
      },
      value: meta?.printer_model ?? "—",
    });
  }

  if (preferences.material) {
    rows.push({
      get label() {
        return uiText("MATERIAL");
      },
      value: meta?.material_type ?? "—",
      chip: true,
    });
  }

  if (preferences.filament_profile && meta?.material_brand) {
    rows.push({
      get label() {
        return uiText("FILAMENT PROFILE");
      },
      value: meta.material_brand,
    });
  }

  if (preferences.layer_height) {
    rows.push({
      get label() {
        return uiText("LAYER HEIGHT");
      },
      value: formatMillimeters(meta?.layer_height_mm),
    });
  }

  if (meta?.layer_count != null) {
    rows.push({ label: uiText("LAYERS"), value: formatNumber(meta.layer_count) });
  }
  if (meta?.exposure_time_s != null) {
    rows.push({
      label: uiText("EXPOSURE"),
      value: `${formatNumber(meta.exposure_time_s, { maximumFractionDigits: 3 })} s`,
    });
  }
  if (meta?.resin_volume_ml != null) {
    rows.push({
      label: uiText("RESIN VOLUME"),
      value: `${formatNumber(meta.resin_volume_ml, { maximumFractionDigits: 3 })} ml`,
    });
  }

  if (preferences.first_layer && meta?.first_layer_height_mm) {
    rows.push({
      get label() {
        return uiText("FIRST LAYER");
      },
      value: formatMillimeters(meta.first_layer_height_mm),
    });
  }

  if (preferences.nozzle && meta?.layer_count == null) {
    rows.push({
      get label() {
        return uiText("NOZZLE");
      },
      value: formatMillimeters(meta?.nozzle_diameter_mm),
    });
  }

  if (preferences.infill && meta?.layer_count == null) {
    rows.push({
      get label() {
        return uiText("INFILL");
      },
      value: formatPercent(meta?.infill_percent),
    });
  }

  if (preferences.walls && meta?.wall_loops) {
    rows.push({
      get label() {
        return uiText("WALLS");
      },
      value: String(meta.wall_loops),
    });
  }

  if (preferences.top_bottom && (meta?.top_shell_layers || meta?.bottom_shell_layers)) {
    rows.push({
      get label() {
        return uiText("TOP / BOTTOM");
      },
      value: `${meta?.top_shell_layers ?? "—"} / ${meta?.bottom_shell_layers ?? "—"}`,
    });
  }

  if (
    preferences.supports &&
    meta?.support_material !== null &&
    meta?.support_material !== undefined
  ) {
    rows.push({
      get label() {
        return uiText("SUPPORTS");
      },
      value: meta.support_material ? uiText("Yes") : uiText("No"),
    });
  }

  if (preferences.nozzle_temp && meta?.nozzle_temperature_c) {
    rows.push({
      get label() {
        return uiText("NOZZLE TEMP");
      },
      value: formatTemperature(meta.nozzle_temperature_c),
    });
  }

  if (preferences.bed_temp && meta?.bed_temperature_c) {
    rows.push({
      get label() {
        return uiText("BED TEMP");
      },
      value: formatTemperature(meta.bed_temperature_c),
    });
  }

  if (preferences.estimated_time) {
    rows.push({
      get label() {
        return uiText("EST. TIME");
      },
      value: formatDuration(meta?.estimated_time_s ?? null),
      highlight: true,
    });
  }

  if (preferences.filament_weight && meta?.layer_count == null) {
    rows.push({
      get label() {
        return uiText("FILAMENT");
      },
      value: formatGrams(meta?.filament_weight_g),
    });
  }

  if (preferences.filament_cost && meta?.filament_cost) {
    rows.push({
      get label() {
        return uiText("FILAMENT COST");
      },
      value: formatCost(meta.filament_cost),
    });
  }

  return rows;
}

/** Plate numbers as the slicer labels its plates: 01, 02, … */
export function plateLabel(plate: FilePlate): string {
  return String(plate.number).padStart(2, "0");
}

/** Show only descriptions that add information beyond the Model name. */
export function getModelDescription(model: Pick<ModelRead, "description" | "name">): string | null {
  const text = model.description?.trim();
  return text && text.toLocaleLowerCase() !== model.name.trim().toLocaleLowerCase()
    ? model.description
    : null;
}
