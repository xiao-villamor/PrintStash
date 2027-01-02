import type { FilamentSlot, SliceCatalog, SliceProfile, SliceTarget } from "@/types/slicing";

export const offline: SliceTarget = { printer_id: null, feed_id: null, filament_profile_id: null };

export function materialOptions(
  catalog: SliceCatalog,
  profile: SliceProfile,
  target: SliceTarget,
  expectedSpoolId?: number | null,
) {
  const printer = catalog.printers.find(
    (item) => item.id === target.printer_id && item.profile_ids.includes(profile.id),
  );
  const matches = (value: string) =>
    value.trim().toLowerCase() === profile.material.trim().toLowerCase();
  const feeds = printer?.feeds.filter((feed) => !feed.stale && matches(feed.material)) ?? [];
  const materials = catalog.filaments.filter((item) => matches(item.material));
  const feed = feeds.find((item) => item.id === target.feed_id);
  const selected: SliceTarget = {
    printer_id: printer?.id ?? null,
    feed_id: feed?.id ?? null,
    filament_profile_id:
      materials.find((item) => item.id === target.filament_profile_id)?.id ?? null,
  };
  const staleFeed =
    target.feed_id !== null &&
    (!feed || (expectedSpoolId !== undefined && expectedSpoolId !== feed.spool_id));
  const stale =
    target.printer_id !== selected.printer_id ||
    staleFeed ||
    target.filament_profile_id !== selected.filament_profile_id;
  return { printer, feeds, feed, materials, selected, stale, staleFeed };
}

export function resolveSlot(slot: FilamentSlot, catalog: SliceCatalog, printerId: number | null) {
  const profile = catalog.profiles.find(
    (item) => item.id === slot.profile_id && item.sha256 === slot.profile_sha256,
  );
  if (!profile) return null;
  const { supply } = slot;
  const loaded = supply && "feed_id" in supply ? supply : null;
  const price = supply && "filament_profile_id" in supply ? supply : null;
  return materialOptions(
    catalog,
    profile,
    {
      printer_id: printerId,
      feed_id: loaded?.feed_id ?? null,
      filament_profile_id: price?.filament_profile_id ?? null,
    },
    loaded?.spool_id,
  );
}

export function slotSupplyValid(
  slot: FilamentSlot,
  catalog: SliceCatalog,
  printerId: number | null,
) {
  return resolveSlot(slot, catalog, printerId)?.stale === false;
}

interface PrinterChoice {
  value: string;
  name: string;
  printerId: number | null;
  profiles: SliceProfile[];
}

export function printerChoices(catalog: SliceCatalog) {
  const saved: PrinterChoice[] = [];
  for (const printer of catalog.printers) {
    const profiles = catalog.profiles.filter((item) => printer.profile_ids.includes(item.id));
    if (profiles.length)
      saved.push({
        value: `printer:${printer.id}`,
        name: printer.name,
        printerId: printer.id,
        profiles,
      });
  }
  const models = new Map<string, PrinterChoice>();
  for (const profile of catalog.profiles) {
    const name = profile.machine_model;
    const existing = models.get(name);
    if (existing) existing.profiles.push(profile);
    else models.set(name, { value: `profile:${name}`, name, printerId: null, profiles: [profile] });
  }
  return { saved, generic: Array.from(models.values()) };
}

export function preferredProfile(rows: SliceProfile[], current: SliceProfile) {
  const matches = rows.filter((item) => item.nozzle_mm === current.nozzle_mm);
  const candidates = matches.length ? matches : rows;
  return (
    candidates.find((item) => item.id === current.id) ??
    candidates.find(
      (item) => item.filament === current.filament && item.process === current.process,
    ) ??
    candidates.find((item) => item.filament === current.filament) ??
    candidates.find(
      (item) => item.material === current.material && item.process === current.process,
    ) ??
    candidates.find((item) => item.material === current.material) ??
    candidates.find((item) => item.process === current.process) ??
    candidates[0]
  );
}
