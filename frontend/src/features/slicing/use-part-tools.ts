import { useMemo, useState } from "react";
import type {
  FilamentSlot,
  SliceCatalog,
  SliceProfile,
  SliceTarget,
  SlicingEngine,
} from "@/types/slicing";
import type { PaintLayer } from "./face-paint";
import { activePlate, type PlateBook } from "./plate-book";
import type { SurfaceTools } from "./plate-objects";
import {
  availableFeatures,
  currentSlots,
  paletteProfiles,
  partIssue,
  type PartIssue,
  type PartTab,
} from "./part-policy";
import { slotSupplyValid } from "./slot-supply";

type VolumeMode = "translate" | "scale";

function supplyIssue(
  slots: FilamentSlot[],
  catalog: SliceCatalog,
  target: SliceTarget,
  spoolId: number | null,
  plate: number,
): PartIssue | null {
  const feeds = new Set(target.feed_id ? [target.feed_id] : []);
  const spools = new Set(target.feed_id && spoolId != null ? [spoolId] : []);
  const location = { plate, object: 1, tab: "partFilaments" as const };
  for (const slot of slots.slice(1)) {
    if (!slot.supply) continue;
    if (!slotSupplyValid(slot, catalog, target.printer_id))
      return { ...location, kind: "slotStale" };
    if (!("feed_id" in slot.supply)) continue;
    const { feed_id, spool_id } = slot.supply;
    if (feeds.has(feed_id) || (spool_id !== null && spools.has(spool_id)))
      return { ...location, kind: "slotRepeated" };
    feeds.add(feed_id);
    if (spool_id !== null) spools.add(spool_id);
  }
  return null;
}

export function usePartTools(
  engine: SlicingEngine,
  catalog: SliceCatalog,
  profile: SliceProfile,
  book: PlateBook,
  target: SliceTarget,
  spoolId: number | null,
) {
  const [panel, setTab] = useState<PartTab | null>(null);
  const [requested, setLayer] = useState<PaintLayer | null>(null);
  const [support, setSupport] = useState(1);
  const [color, setColor] = useState(2);
  const [diameter, setDiameter] = useState(4);
  const [mode, setMode] = useState<VolumeMode>("translate");
  const [boxIndex, setBox] = useState(0);

  const {
    present: { items, selected },
    issue: editIssue,
  } = activePlate(book).history;
  const piece = items[selected];
  const { pose } = piece;
  const features = availableFeatures(engine.capabilities ?? [], profile);
  const canEdit = features.includes("object_settings");
  const multicolor = features.includes("multicolor");
  const canModify = features.includes("modifiers");
  const canSupport = features.includes("support_paint");
  const canColor = features.includes("color_paint");
  const layers: PaintLayer[] = [];
  if (canSupport || pose.supports?.length) layers.push("supports");
  if (canColor || pose.colors?.length) layers.push("colors");
  const layer =
    requested && layers.includes(requested)
      ? requested
      : pose.colors?.length && !pose.supports?.length
        ? "colors"
        : layers[0];
  const slots = useMemo(
    () => currentSlots(book.filaments ?? [], profile),
    [book.filaments, profile],
  );
  const choices = paletteProfiles(profile, catalog.profiles);
  const tabs: PartTab[] = [];
  if (canEdit || pose.overrides || multicolor || (pose.filament ?? 1) > 1)
    tabs.push("partSettings");
  if (multicolor || slots.length) tabs.push("partFilaments");
  if (layers.length) tabs.push("partPaint");
  if (canModify || pose.modifiers?.length) tabs.push("partModifiers");
  const tab = panel && tabs.includes(panel) ? panel : panel ? (tabs[0] ?? null) : null;
  const issue =
    partIssue(book, features, profile, choices) ??
    supplyIssue(slots, catalog, target, spoolId, book.selected);
  const index = Math.max(0, Math.min(boxIndex, (pose.modifiers?.length ?? 0) - 1));
  const box = pose.modifiers?.[index];
  const paintable = layer === "supports" ? canSupport : canColor && slots.length > 1;
  const ink = layer === "supports" ? support : Math.min(color, slots.length);
  const surface = useMemo<SurfaceTools>(
    () => ({
      filaments: slots,
      brush: tab === "partPaint" && paintable ? { layer, diameter, ink } : undefined,
      modifier: tab === "partModifiers" && box && canModify ? { index, mode } : undefined,
    }),
    [tab, paintable, layer, diameter, ink, box, canModify, index, mode, slots],
  );

  return {
    paintRejected: editIssue === "paintLimit",
    tabs,
    tab,
    setTab,
    issue,
    slots,
    choices,
    multicolor,
    canEdit,
    canModify,
    canSupport,
    canColor,
    layers,
    layer,
    setLayer,
    ink,
    setInk: layer === "supports" ? setSupport : setColor,
    diameter,
    setDiameter,
    mode,
    setMode,
    index,
    setBox,
    box,
    surface,
    piece,
  };
}

export type PartTools = ReturnType<typeof usePartTools>;
