/** Groups reported slots by the physical unit an operator can point at. */
import { uiText } from "@/lib/locale";
import type { MaterialSlotRead } from "@/types";

interface BankPosition {
  bank: string;
  name: string;
  position: string;
  label: string;
}

interface SlotBank extends Pick<BankPosition, "bank" | "name"> {
  slots: Array<Pick<BankPosition, "position" | "label"> & { slot: MaterialSlotRead }>;
}

interface SlotBanks {
  banks: SlotBank[];
  external: MaterialSlotRead[];
  other: MaterialSlotRead[];
}

function bankPosition({ source, slot_key }: MaterialSlotRead): BankPosition | null {
  const [, unit, position] = /^(?:ams|qidi_box|creality_cfs):([^:]+):([^:]+)$/.exec(slot_key) ?? [];
  if (!unit || !position) return null;
  const bank = `${source}:${unit}`;
  switch (source) {
    case "bambu_ams":
      return {
        bank,
        name: uiText("AMS {value1}", { value1: unit }),
        position,
        label: uiText("Tray {value1}", { value1: position }),
      };
    case "qidi_box":
      // The key's Box index counts from zero; operators number Boxes from one.
      return {
        bank,
        name: uiText("QIDI Box {value1}", { value1: String(Number(unit) + 1) }),
        position,
        label: uiText("Slot {value1}", { value1: position }),
      };
    case "creality_cfs":
      return {
        bank,
        name: uiText("CFS {value1}", { value1: unit }),
        position,
        label: uiText("Slot {value1}", { value1: position }),
      };
    case "manual":
    case "moonraker_spoolman":
      return null;
  }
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
      const bank = banks.get(place.bank) ?? { bank: place.bank, name: place.name, slots: [] };
      bank.slots.push({ position: place.position, label: place.label, slot });
      banks.set(place.bank, bank);
    } else if (
      slot.source === "bambu_ams" &&
      (slot.slot_key === "external" || slot.slot_key === "external:254")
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
