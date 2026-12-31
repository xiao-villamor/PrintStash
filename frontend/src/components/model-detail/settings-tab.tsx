"use client";

import { slicerDisplayName } from "./presentation";
import type { ReactNode } from "react";
import {
  formatCost,
  formatMillimeters,
  formatNumber,
  formatPercent,
  formatTemperature,
} from "@/lib/format";
import { uiText } from "@/lib/locale";
import { useUiLocale, type MessageKey } from "@/lib/i18n";
import type { MetadataPreferences } from "@/lib/metadata-preferences";
import type { MetadataRead } from "@/types";
import type { PrintSettingRow } from "./presentation";
import { Localized } from "@/components/ui/localized";
import type { GcodePlates } from "@/lib/api/plates";
import { PlateEstimates } from "./plate-estimates";
import { MissingFact } from "./missing-fact";
import { InspectorSection, PropertyList, PropertyRow, SoftCard } from "./inspector-section";
import { formatPlateEstimate } from "./format-plate-estimate";

interface SettingValue {
  labelKey: MessageKey;
  value: string | null;
  visible: boolean;
}
interface SettingGroup {
  titleKey: MessageKey;
  rows: SettingValue[];
}

function SettingRows({ group, reading }: { group: SettingGroup; reading: boolean }) {
  return (
    <>
      {group.rows
        .filter((row) => row.visible)
        .map((row) => (
          <PropertyRow key={row.labelKey} label={uiText(row.labelKey)}>
            {row.value ?? <MissingFact reading={reading} />}
          </PropertyRow>
        ))}
    </>
  );
}

/** Recorded settings retain zero/false values; display preferences only hide fields. */
export function SettingsTab({
  meta,
  preferences,
  headerActions,
  revisionPicker,
  sourceProject,
  emptyAction,
  hasSlicedRevision = false,
  plateEstimates,
  selectedSlicedPlate = null,
  fileName,
  reading = false,
}: {
  meta: MetadataRead | null | undefined;
  printSettingRows: PrintSettingRow[];
  preferences: MetadataPreferences;
  headerActions?: ReactNode;
  revisionPicker?: ReactNode;
  sourceProject?: ReactNode;
  emptyAction?: ReactNode;
  hasSlicedRevision?: boolean;
  plateEstimates?: GcodePlates | null;
  selectedSlicedPlate?: number | null;
  /** The inspected revision's file, listed as a setup row. */
  fileName?: string;
  reading?: boolean;
}) {
  useUiLocale();
  const slicer = slicerDisplayName(meta);
  const hasMeshGeometry = meta?.volume_mm3 != null || meta?.triangle_count != null;
  const hasEmbeddedSlicerMetadata = Boolean(
    meta &&
    [
      meta.slicer_name,
      meta.slicer_version,
      meta.printer_model,
      meta.nozzle_diameter_mm,
      meta.layer_height_mm,
      meta.first_layer_height_mm,
      meta.material_type,
      meta.material_brand,
      meta.infill_percent,
      meta.wall_loops,
      meta.top_shell_layers,
      meta.bottom_shell_layers,
      meta.support_material,
      meta.nozzle_temperature_c,
      meta.bed_temperature_c,
      meta.layer_count,
      meta.exposure_time_s,
      meta.resin_volume_ml,
      meta.estimated_time_s,
      meta.filament_weight_g,
      meta.filament_length_mm,
      meta.filament_cost,
    ].some((value) => value !== null),
  );
  const geometryOnly = hasMeshGeometry && !hasEmbeddedSlicerMetadata && !hasSlicedRevision;
  const showSourceProjectFirst =
    Boolean(sourceProject) && !hasEmbeddedSlicerMetadata && !hasSlicedRevision;
  const resin = meta?.layer_count != null;
  const text = (value: string | null | undefined) =>
    value === null || value === undefined || value === "" ? null : value;
  const number = (value: number | null | undefined, format: (value: number) => string) =>
    value == null ? null : format(value);
  const left: SettingGroup[] = [
    {
      titleKey: "Printer & material",
      rows: [
        {
          labelKey: "Printer profile",
          value: text(meta?.printer_model),
          visible: preferences.printer_profile,
        },
        { labelKey: "Material", value: text(meta?.material_type), visible: preferences.material },
        {
          labelKey: "Filament profile",
          value: text(meta?.material_brand),
          visible: preferences.filament_profile,
        },
      ],
    },
    {
      titleKey: "Temperatures",
      rows: [
        {
          labelKey: "Nozzle temperature",
          value: number(meta?.nozzle_temperature_c, formatTemperature),
          visible: preferences.nozzle_temp && !resin,
        },
        {
          labelKey: "Bed temperature",
          value: number(meta?.bed_temperature_c, formatTemperature),
          visible: preferences.bed_temp && !resin,
        },
      ],
    },
    {
      titleKey: "Estimates",
      rows: [
        {
          labelKey: "Estimated time",
          value: number(meta?.estimated_time_s, (value) =>
            formatPlateEstimate("estimated_time_s", value),
          ),
          visible: preferences.estimated_time,
        },
        {
          labelKey: "Filament weight",
          value: number(meta?.filament_weight_g, (value) =>
            formatPlateEstimate("filament_weight_g", value),
          ),
          visible: preferences.filament_weight && !resin,
        },
        {
          labelKey: "Filament cost",
          value: number(meta?.filament_cost, formatCost),
          visible: preferences.filament_cost && !resin,
        },
        {
          labelKey: "RESIN VOLUME",
          value: number(
            meta?.resin_volume_ml,
            (value) => `${formatNumber(value, { maximumFractionDigits: 3 })} ml`,
          ),
          visible: meta?.resin_volume_ml != null,
        },
      ],
    },
  ];
  const structure: SettingGroup = {
    titleKey: "Layers & structure",
    rows: [
      {
        labelKey: "Layer height",
        value: number(meta?.layer_height_mm, formatMillimeters),
        visible: preferences.layer_height,
      },
      {
        labelKey: "First layer",
        value: number(meta?.first_layer_height_mm, formatMillimeters),
        visible: preferences.first_layer,
      },
      {
        labelKey: "Nozzle",
        value: number(meta?.nozzle_diameter_mm, formatMillimeters),
        visible: preferences.nozzle && !resin,
      },
      {
        labelKey: "Infill",
        value: number(meta?.infill_percent, formatPercent),
        visible: preferences.infill && !resin,
      },
      {
        labelKey: "Walls",
        value: number(meta?.wall_loops, String),
        visible: preferences.walls && !resin,
      },
      {
        labelKey: "Top / bottom",
        value:
          meta?.top_shell_layers == null && meta?.bottom_shell_layers == null
            ? null
            : `${meta?.top_shell_layers ?? uiText("Not recorded")} / ${meta?.bottom_shell_layers ?? uiText("Not recorded")}`,
        visible: preferences.top_bottom && !resin,
      },
      {
        labelKey: "Supports",
        value: meta?.support_material == null ? null : uiText(meta.support_material ? "Yes" : "No"),
        visible: preferences.supports && !resin,
      },
      {
        labelKey: "LAYERS",
        value: number(meta?.layer_count, formatNumber),
        visible: meta?.layer_count != null,
      },
      {
        labelKey: "EXPOSURE",
        value: number(
          meta?.exposure_time_s,
          (value) => `${formatNumber(value, { maximumFractionDigits: 3 })} s`,
        ),
        visible: meta?.exposure_time_s != null,
      },
    ],
  };
  const geometry: SettingGroup = {
    titleKey: "Mesh Geometry",
    rows: [
      {
        labelKey: "VOLUME",
        value: number(meta?.volume_mm3, (value) =>
          value < 1000
            ? `${formatNumber(value, { minimumFractionDigits: 1, maximumFractionDigits: 1 })} mm³`
            : `${formatNumber(value / 1000, { minimumFractionDigits: 2, maximumFractionDigits: 2 })} cm³`,
        ),
        visible: preferences.mesh_volume && meta?.volume_mm3 != null,
      },
      {
        labelKey: "TRIANGLES",
        value: number(meta?.triangle_count, formatNumber),
        visible: preferences.mesh_triangles && meta?.triangle_count != null,
      },
    ],
  };
  if (emptyAction && !sourceProject) {
    return (
      <section className="space-y-2">
        <h2 className="text-base font-semibold">{uiText("Print settings")}</h2>
        <p className="text-sm text-muted-foreground">{uiText("No sliced G-code revisions yet.")}</p>
        {emptyAction}
      </section>
    );
  }
  // Time, filament and cost live in the plate table; resin volume has no plate
  // column, so it stays a setup row rather than disappearing.
  const resinVolume: SettingGroup = {
    titleKey: "Estimates",
    rows: left[2].rows.filter((row) => row.labelKey === "RESIN VOLUME"),
  };
  const setupGroups = [left[0], left[1], structure, resinVolume];
  const wholeEstimate = {
    estimated_time_s: meta?.estimated_time_s ?? null,
    filament_weight_g: meta?.filament_weight_g ?? null,
    filament_cost: meta?.filament_cost ?? null,
  };
  const hasEstimates =
    (plateEstimates?.plates.length ?? 0) > 0 ||
    wholeEstimate.estimated_time_s !== null ||
    wholeEstimate.filament_weight_g !== null ||
    wholeEstimate.filament_cost !== null;
  const estimateData =
    plateEstimates && plateEstimates.plates.length > 0
      ? plateEstimates
      : {
          plates: [1],
          identities: [],
          plate_metadata: [{ number: 1, metadata: wholeEstimate }],
        };
  const plateCount = estimateData.plates.length;
  return (
    <Localized>
      <section className="@container/settings space-y-5" aria-label={uiText("Print settings")}>
        {(revisionPicker || headerActions) && (
          <div className="flex flex-wrap items-center justify-between gap-3">
            {revisionPicker}
            {headerActions}
          </div>
        )}
        {showSourceProjectFirst ? null : geometryOnly ? (
          <p className="text-sm leading-relaxed text-muted-foreground">
            {uiText(
              "This file contains mesh geometry only. Printer, material, and slicer settings are not embedded. Add a sliced G-code or 3MF revision to capture them.",
            )}
          </p>
        ) : (
          <>
            {!hasEmbeddedSlicerMetadata && (
              <p className="text-sm text-muted-foreground">
                {reading
                  ? uiText("Reading file…")
                  : hasSlicedRevision
                    ? uiText("No print settings are available for this sliced revision.")
                    : uiText(
                        "No print settings recorded yet. Add a sliced G-code revision to capture them.",
                      )}
              </p>
            )}
            {hasEmbeddedSlicerMetadata && hasEstimates && (
              <InspectorSection
                title={
                  plateCount > 1
                    ? `${uiText("Plate estimates")} · ${uiText("G-code estimate · sum of {count} plates", { count: plateCount })}`
                    : `${uiText("Plate estimates")} · ${uiText("G-code estimate")}`
                }
              >
                <PlateEstimates
                  data={estimateData}
                  selected={selectedSlicedPlate}
                  showTime={preferences.estimated_time}
                  showWeight={preferences.filament_weight && !resin}
                  showCost={preferences.filament_cost && !resin}
                />
              </InspectorSection>
            )}
            {hasEmbeddedSlicerMetadata && (
              <InspectorSection title={uiText("Print setup · read from the G-code")}>
                <SoftCard>
                  <PropertyList label={uiText("Print setup")}>
                    {setupGroups.map((group) => (
                      <SettingRows key={group.titleKey} group={group} reading={reading} />
                    ))}
                    <PropertyRow label={uiText("Plates")}>{String(plateCount)}</PropertyRow>
                    {fileName && <PropertyRow label={uiText("File")}>{fileName}</PropertyRow>}
                    {preferences.slicer_info && (
                      <PropertyRow label={uiText("Sliced with")}>
                        {slicer ?? (
                          <span className="text-muted-foreground">{uiText("Not recorded")}</span>
                        )}
                      </PropertyRow>
                    )}
                  </PropertyList>
                </SoftCard>
              </InspectorSection>
            )}
          </>
        )}
        {geometry.rows.some((row) => row.visible) && (
          <InspectorSection title={uiText(geometry.titleKey)}>
            <SoftCard>
              <PropertyList>
                <SettingRows group={geometry} reading={reading} />
              </PropertyList>
            </SoftCard>
          </InspectorSection>
        )}
        {sourceProject}
      </section>
    </Localized>
  );
}
