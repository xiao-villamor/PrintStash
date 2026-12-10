import { useState } from "react";
import { useQueries } from "@tanstack/react-query";
import { inputClasses } from "@/components/ui/input";
import { printerMaterialsOptions } from "@/features/printers/materials";
import { FLEET_LIVE_REFRESH_MS } from "@/features/printers/queries";
import { formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";
import type { PlateFilament } from "@/lib/api/plates";
import type { FeedSelection, MaterialSlotRead } from "@/types/printers";

export function feedHoldLabel(code: string): string {
  switch (code) {
    case "feed_assignment_required":
      return uiText("Assign a feed for each filament.");
    case "feed_slot_empty":
      return uiText("An assigned feed is empty.");
    case "feed_material_changed":
      return uiText("An assigned feed has a different material.");
    case "feed_color_changed":
      return uiText("An assigned feed has a different color.");
    case "feed_unit_missing":
      return uiText("An assigned AMS unit is missing.");
    case "feed_mapping_unsupported":
      return uiText("Feed assignment is unavailable for this printer or AMS.");
    default:
      return uiText("Current feed information is unavailable.");
  }
}

function sameMaterial(slot: MaterialSlotRead, filament: PlateFilament) {
  return (
    !!slot.material_type &&
    slot.material_type.toLowerCase() === filament.material_type?.toLowerCase()
  );
}

function isSelectable(slot: MaterialSlotRead, filament: PlateFilament) {
  return (
    !slot.stale &&
    slot.state === "loaded" &&
    !!slot.color_hex &&
    sameMaterial(slot, filament) &&
    (slot.slot_key === "external" || /^ams:[0-3]:[0-3]$/.test(slot.slot_key))
  );
}

interface FeedTarget {
  id: number;
  name: string;
}

export function useProjectFeeds(
  key: string,
  targets: FeedTarget[],
  filaments: PlateFilament[],
  stored?: FeedSelection[],
) {
  const reads = useQueries({
    queries: targets.map((target) => ({
      ...printerMaterialsOptions(target.id),
      refetchInterval: FLEET_LIVE_REFRESH_MS,
    })),
  });
  const [choices, setChoices] = useState<Record<string, FeedSelection | null>>({});
  const pickers = targets.map((target, targetIndex) => {
    const read = reads[targetIndex];
    const slots = (read.data?.slots ?? []).filter((slot) => slot.source === "bambu_ams");
    const hasAms = slots.some((slot) => slot.slot_key.startsWith("ams:"));
    if (!filaments.length) {
      return {
        printerId: target.id,
        assignments: [],
        invalid: hasAms,
        field: hasAms ? (
          <p key={target.id} className="text-sm text-warning">
            {feedHoldLabel("feed_state_unknown")}
          </p>
        ) : null,
      };
    }
    const useAssignment = filaments.length > 1 && hasAms;
    const rows = filaments.map((filament) => {
      const fieldKey = [key, target.id, filament.tool_index].join("/");
      const persisted = stored?.find((row) => row.filament_index === filament.tool_index);
      const proposals = slots.filter(
        (slot) => isSelectable(slot, filament) && slot.color_hex === filament.color_hex,
      );
      const proposal = proposals.length === 1 ? proposals[0] : undefined;
      const original = choices[fieldKey] === undefined ? persisted : choices[fieldKey];
      const selected =
        original?.slot_key ??
        (useAssignment && choices[fieldKey] !== null ? proposal?.slot_key : "") ??
        "";
      const live = slots.find((slot) => slot.slot_key === selected);
      const valid = live && isSelectable(live, filament);
      const selection =
        valid && live.material_type && live.color_hex
          ? {
              filament_index: filament.tool_index,
              slot_key: selected,
              expected_material: original?.expected_material ?? live.material_type,
              expected_color: original?.expected_color ?? live.color_hex,
              expected_tray_uuid: original ? original.expected_tray_uuid : live.tray_uuid,
            }
          : null;
      const changed =
        valid &&
        original &&
        (live.color_hex !== original.expected_color ||
          live.material_type?.toLowerCase() !== original.expected_material.toLowerCase());
      const unavailable = (!!selected && !valid) || !!changed;
      const field = (
        <label key={fieldKey} className="grid gap-1 text-sm">
          <span className="flex items-center gap-2">
            {filament.color_hex && (
              <span
                className="size-3 rounded-full border border-border"
                style={{ backgroundColor: filament.color_hex }}
                aria-hidden
              />
            )}
            {uiText("Filament {value1}", { value1: String(filament.tool_index + 1) })}
            {filament.material_type && (
              <span className="text-muted-foreground">{filament.material_type}</span>
            )}
            {filament.used_g != null && (
              <span className="text-muted-foreground">
                {uiText("{value1} g estimated", { value1: formatNumber(filament.used_g) })}
              </span>
            )}
          </span>
          <select
            className={inputClasses}
            value={changed ? "stale" : selected}
            aria-invalid={unavailable || undefined}
            onChange={(event) => {
              const slot = slots.find((candidate) => candidate.slot_key === event.target.value);
              const selection =
                slot?.material_type && slot.color_hex
                  ? {
                      filament_index: filament.tool_index,
                      slot_key: slot.slot_key,
                      expected_material: slot.material_type,
                      expected_color: slot.color_hex,
                      expected_tray_uuid: slot.tray_uuid,
                    }
                  : null;
              setChoices((current) => ({ ...current, [fieldKey]: selection }));
            }}
          >
            <option value="">{uiText(useAssignment ? "Choose feed" : "Printer chooses")}</option>
            {changed && (
              <option value="stale" disabled>
                {live.label} · {original.expected_color}
              </option>
            )}
            {selected && !slots.some((slot) => slot.slot_key === selected) && (
              <option value={selected} disabled>
                {selected}
              </option>
            )}
            {slots.map((slot) => (
              <option
                key={slot.slot_key}
                value={slot.slot_key}
                disabled={!isSelectable(slot, filament)}
              >
                {slot.label}
                {slot.color_hex && ` · ${slot.color_hex}`}
                {slot.remain_percent != null &&
                  ` · ${uiText("{value1}% remaining (printer-estimated)", {
                    value1: formatNumber(slot.remain_percent),
                  })}`}
              </option>
            ))}
          </select>
          {unavailable && (
            <span className="text-warning">{uiText("Choose a current feed to continue.")}</span>
          )}
        </label>
      );
      return { field, selection, invalid: unavailable || (!selected && useAssignment) };
    });
    const selections = rows.flatMap((row) => (row.selection ? [row.selection] : []));
    const invalid =
      rows.some((row) => row.invalid) ||
      (selections.length > 0 && selections.length !== filaments.length) ||
      ((read.isPending || read.isError) && filaments.length > 1);
    const field = (
      <fieldset key={target.id} className="grid gap-3 border-t border-border pt-3">
        <legend className="pe-2 text-sm font-semibold">
          {targets.length > 1 ? target.name : uiText("Filament feeds")}
        </legend>
        {read.isError && (
          <p className="text-sm text-warning">{feedHoldLabel("feed_state_unknown")}</p>
        )}
        {rows.map((row) => row.field)}
      </fieldset>
    );
    return { printerId: target.id, assignments: selections, invalid, field };
  });
  const fields = pickers.map((picker) => picker.field).filter(Boolean);
  return {
    assignments: Object.fromEntries(
      pickers.map((picker) => [picker.printerId, picker.assignments]),
    ),
    invalid: pickers.some((picker) => picker.invalid),
    fields: fields.length ? fields : null,
  };
}
