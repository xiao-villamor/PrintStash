/** A color must keep its own spool identity while switching profiles or printers. */
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { formatMessage } from "@/lib/locale";
import { sliceCatalog, sliceProfile } from "@/test-support/slicing";
import type { FilamentSlot } from "@/types/slicing";
import english from "../messages/en.json";
import { SlotSupply } from "../slot-supply";
import { slotSupplyValid } from "../materials";

const secondary: FilamentSlot = {
  profile_id: sliceProfile.id,
  profile_sha256: sliceProfile.sha256,
  color: "#EE0000",
};
const loaded = { feed_id: "external:1", spool_id: 4 };

function open(slot: FilamentSlot) {
  const change = vi.fn<(next: FilamentSlot) => void>();
  render(
    <SlotSupply
      slot={slot}
      catalog={sliceCatalog}
      printerId={7}
      onChange={change}
      text={(key, values) => formatMessage("en", english[key], values)}
    />,
  );
  return { change, field: screen.getByRole("combobox"), user: userEvent.setup() };
}

describe("SlotSupply", () => {
  it("assigns the current spool without including stale feeds", async () => {
    const { change, field, user } = open(secondary);
    expect(within(field).queryByRole("option", { name: /Green|Red/ })).not.toBeInTheDocument();
    await user.selectOptions(field, within(field).getByRole("option", { name: /Natural/ }));
    expect(change).toHaveBeenCalledWith({ ...secondary, supply: loaded });
  });

  it("switches to an inventory rate", async () => {
    const { change, field, user } = open({ ...secondary, supply: loaded });
    await user.selectOptions(field, within(field).getByRole("option", { name: "PLA White" }));
    expect(change).toHaveBeenCalledWith({ ...secondary, supply: { filament_profile_id: 12 } });
  });

  it("clears an invalid selection explicitly", async () => {
    const { change, field, user } = open({ ...secondary, supply: { ...loaded, spool_id: 91 } });
    expect(field).toHaveDisplayValue("Unavailable");
    await user.selectOptions(field, within(field).getByRole("option", { name: "Preset only" }));
    expect(change).toHaveBeenCalledWith(secondary);
  });

  it.each([
    [loaded, 99],
    [{ ...loaded, feed_id: "a:1" }, 7],
    [{ ...loaded, feed_id: "a:2" }, 7],
    [{ filament_profile_id: 13 }, null],
    [{ ...loaded, spool_id: 5 }, 7],
  ] as const)("rejects a stale assignment", (supply, printer) => {
    expect(slotSupplyValid({ ...secondary, supply }, sliceCatalog, printer)).toBe(false);
  });
});
