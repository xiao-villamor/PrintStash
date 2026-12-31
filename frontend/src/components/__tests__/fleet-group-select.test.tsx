/** The queue and the printers offer the same groups, and never hide the one in the address. */
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { FleetGroupSelect } from "@/components/fleet-group-select";
import type { FleetScope } from "@/components/fleet-scope";
import { aPrinter } from "@/test-support/factories";

describe("FleetGroupSelect", () => {
  const printers = [null, "Workshop", "Lab", " Lab ", " "].map((group, id) =>
    aPrinter({ id: id + 1, group }),
  );
  const names = () => screen.getAllByRole("option").map((option) => option.textContent);
  function open(group: string | null) {
    const onChange = vi.fn<(scope: FleetScope) => void>();
    render(
      <FleetGroupSelect printers={printers} group={group} onChange={onChange} className="w-44" />,
    );
    return { onChange, select: screen.getByRole("combobox", { name: "Group" }) };
  }

  it("lists each group once with the ungrouped printers last", () => {
    open(null);

    expect(names()).toEqual(["All groups", "Lab", "Workshop", "Ungrouped"]);
  });

  it("keeps showing a chosen group that no printer has", () => {
    const { select } = open("group:Gone");

    expect(select).toHaveDisplayValue("Gone");
  });

  it.each([
    ["Workshop", "group:Workshop"],
    ["Ungrouped", "ungrouped"],
    ["All groups", null],
  ])("narrows the fleet to %s", async (name, group) => {
    const { onChange, select } = open("group:Lab");

    await userEvent.selectOptions(select, name);

    expect(onChange).toHaveBeenCalledExactlyOnceWith({ printer: null, group });
  });
});
