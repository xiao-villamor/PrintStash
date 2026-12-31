import { uiText } from "@/lib/locale";
import type { MaterialSlotRead } from "@/types";

const AMS_LETTERS = "ABCDEFGH";
const FIRST_SINGLE_SPOOL_AMS = 128;

function amsName(unit: string): string {
  const number = Number(unit);
  if (AMS_LETTERS[number]) return AMS_LETTERS[number];
  const single = AMS_LETTERS[number - FIRST_SINGLE_SPOOL_AMS];
  return single ? `HT-${single}` : unit;
}

/** “A1” to “D4”, the name a tray has on the printer's own screen. */
export function amsTrayName(unit: string, position: string): string {
  const name = amsName(unit);
  if (name.startsWith("HT-")) return name;
  return AMS_LETTERS.includes(name) ? `${name}${Number(position) + 1}` : `${name}-${position}`;
}

/** The name of a feed by its key, for a person who looks for it on the printer. */
export function feedLabel(key: string): string {
  if (key === "external") return uiText("External spool");
  const ams = /^ams:(\d+):(\d+)$/.exec(key);
  return ams ? `AMS ${amsTrayName(ams[1], ams[2])}` : key;
}

interface BankPosition {
  bank: string;
  unit: string;
  name: string;
  position: string;
  label: string;
}

interface SlotBank extends Pick<BankPosition, "bank" | "unit" | "name"> {
  slots: Array<Pick<BankPosition, "position" | "label"> & { slot: MaterialSlotRead }>;
}

interface SlotBanks {
  banks: SlotBank[];
  external: MaterialSlotRead[];
  other: MaterialSlotRead[];
}

function namedByModel(label: string): { name: string; place: string } | null {
  const [, name, place] = /^(AMS .+)-(\d+)$/.exec(label) ?? [];
  return name && place ? { name, place } : null;
}

const STATION_KEY =
  /^(ams|qidi_box|creality_cfs|snapmaker_u1|happy_hare|moonraker_lanes|flashforge_station|elegoo_canvas):([^:]+):([^:]+)$/;

function stationOf(prefix: string): MaterialSlotRead["source"] | null {
  switch (prefix) {
    case "ams":
      return "bambu_ams";
    case "qidi_box":
    case "creality_cfs":
    case "snapmaker_u1":
    case "happy_hare":
    case "moonraker_lanes":
    case "flashforge_station":
    case "elegoo_canvas":
      return prefix;
    default:
      return null;
  }
}

function bankPosition({
  source,
  slot_key,
  label,
}: Pick<MaterialSlotRead, "source" | "slot_key" | "label">): BankPosition | null {
  const [, , unit, position] = STATION_KEY.exec(slot_key) ?? [];
  if (!unit || !position) return null;
  const bank = `${source}:${unit}`;
  switch (source) {
    case "bambu_ams": {
      const model = namedByModel(label);
      return {
        bank,
        unit,
        name: model?.name ?? uiText("AMS {value1}", { value1: amsName(unit) }),
        position,
        label: model
          ? uiText("Slot {value1}", { value1: model.place })
          : amsTrayName(unit, position),
      };
    }
    case "qidi_box":
      return {
        bank,
        unit,
        name: uiText("QIDI Box {value1}", { value1: String(Number(unit) + 1) }),
        position,
        label: uiText("Slot {value1}", { value1: position }),
      };
    case "creality_cfs":
      return {
        bank,
        unit,
        name: uiText("CFS {value1}", { value1: unit }),
        position,
        label: uiText("Slot {value1}", { value1: position }),
      };
    case "snapmaker_u1":
      return {
        bank,
        unit,
        name: uiText("materials.toolheads"),
        position,
        label: uiText("materials.toolhead", { number: position }),
      };
    case "happy_hare":
      return {
        bank,
        unit,
        name: uiText("materials.multiMaterialUnit"),
        position,
        label: uiText("materials.gate", { number: position }),
      };
    case "moonraker_lanes":
      return {
        bank,
        unit,
        name: uiText("materials.filamentLanes"),
        position,
        label: uiText("materials.lane", { number: position }),
      };
    case "flashforge_station":
      return {
        bank,
        unit,
        name: uiText("materials.materialStation"),
        position,
        label: uiText("Slot {value1}", { value1: position }),
      };
    case "elegoo_canvas":
      return {
        bank,
        unit,
        name: uiText("materials.canvasUnit", { number: String(Number(unit) + 1) }),
        position,
        label: uiText("Slot {value1}", { value1: position }),
      };
    case "manual":
    case "moonraker_spoolman":
      return null;
  }
}

/** An input beside the banks. Only a Bambu printer can have two, numbered as it does. */
export function externalSpoolLabel(
  slot: Pick<MaterialSlotRead, "slot_key">,
  inputs: number,
): string {
  if (inputs === 1 && slot.slot_key !== "external:254") return uiText("External spool");
  return uiText("External spool {value1}", {
    value1: slot.slot_key === "external:254" ? "254" : "255",
  });
}

interface SlotName {
  place: string;
  full: string;
}

/** A loaded slot outside its bank: its place alone, and with the unit that holds it. */
export function loadedSlotName({
  slot_key,
  label,
}: Pick<MaterialSlotRead, "slot_key" | "label">): SlotName {
  const source = stationOf(STATION_KEY.exec(slot_key)?.[1] ?? "");
  const position = source && bankPosition({ source, slot_key, label });
  if (position) {
    return {
      place:
        source === "bambu_ams" ? amsTrayName(position.unit, position.position) : position.label,
      full: source === "snapmaker_u1" ? position.label : `${position.name} · ${position.label}`,
    };
  }
  const name =
    slot_key === "external" || slot_key.endsWith(":external") ? uiText("External spool") : label;
  return { place: name, full: name };
}

/** Slots worth showing: a Moonraker row only carries its spool reference. */
export function reportedSlots(slots: readonly MaterialSlotRead[]): MaterialSlotRead[] {
  return slots.filter(
    (slot) => slot.source !== "moonraker_spoolman" || slot.external_spool_id != null,
  );
}

export function groupSlots(slots: readonly MaterialSlotRead[]): SlotBanks {
  const banks = new Map<string, SlotBank>();
  const external: MaterialSlotRead[] = [];
  const other: MaterialSlotRead[] = [];
  for (const slot of slots) {
    const place = bankPosition(slot);
    if (place) {
      const { bank: key, unit, name } = place;
      const bank = banks.get(key) ?? { bank: key, unit, name, slots: [] };
      bank.slots.push({ position: place.position, label: place.label, slot });
      banks.set(place.bank, bank);
    } else if (
      slot.slot_key === "qidi_box:external" ||
      slot.slot_key === "creality_cfs:external" ||
      (slot.source === "bambu_ams" &&
        (slot.slot_key === "external" || slot.slot_key === "external:254"))
    ) {
      external.push(slot);
    } else {
      other.push(slot);
    }
  }
  for (const bank of banks.values()) {
    bank.slots.sort((left, right) =>
      left.position.localeCompare(right.position, undefined, { numeric: true }),
    );
  }
  return { banks: [...banks.values()], external, other };
}
