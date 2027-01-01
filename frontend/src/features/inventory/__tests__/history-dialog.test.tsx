/** The history explains a balance: every change, its sign and its reason, however long it grows. */
import "@testing-library/jest-dom/vitest";
import { within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { aLocalSpool } from "@/test-support/factories";
import { INVENTORY, openFromRow, renderInventory } from "@/test-support/inventory";
import { json } from "@/test-support/render";
import type { SpoolMovement } from "@/types/inventory";

const HISTORY = `GET ${INVENTORY}/spools/7/history`;
const openHistory = () => openFromRow(/Ocean PLA/, "History");

function aMovement(override: Partial<SpoolMovement> = {}): SpoolMovement {
  return {
    id: 1,
    kind: "opening",
    delta_g: 1000,
    balance_g: 1000,
    reason: "Opening balance",
    created_at: "2026-01-01T00:00:00Z",
    ...override,
  };
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("SpoolHistoryDialog", () => {
  it("shows the source number for an imported opening", async () => {
    renderInventory([aLocalSpool()], {
      routes: { [HISTORY]: json([aMovement({ reason: "Spoolman #17" })]) },
    });
    const dialog = await openHistory();
    expect(await dialog.findByText("Spoolman #17")).toBeVisible();
  });
  it("explains each balance, newest first", async () => {
    renderInventory([aLocalSpool({ remaining_g: 625 })], {
      routes: {
        [HISTORY]: json([
          aMovement({ id: 2, kind: "gross", delta_g: -375, balance_g: 625, reason: "Long print" }),
          aMovement(),
        ]),
      },
    });
    const dialog = await openHistory();

    const [weighed, opening] = (await dialog.findAllByRole("row")).slice(1);
    expect(
      within(weighed)
        .getAllByRole("cell")
        .map((cell) => cell.textContent),
    ).toEqual(["-375 g", "625 g"]);
    expect(within(weighed).getByRole("rowheader")).toHaveTextContent("Long print");
    expect(within(opening).getByRole("rowheader")).toHaveTextContent("Added to the inventory");
  });

  it("continues below the last movement of a full page", async () => {
    const page = Array.from({ length: 100 }, (_, index) =>
      aMovement({ id: 101 - index, kind: "adjust", reason: `Change ${101 - index}` }),
    );
    const app = renderInventory([aLocalSpool()], {
      routes: {
        [HISTORY]: json(page),
        [`${HISTORY}?limit=100&before=2`]: json([aMovement()]),
      },
    });
    const dialog = await openHistory();

    await userEvent.click(await dialog.findByRole("button", { name: "Show more" }));

    expect(await dialog.findByText("Added to the inventory")).toBeVisible();
    expect(dialog.getByText("Change 101")).toBeVisible();
    expect(dialog.queryByRole("button", { name: "Show more" })).toBeNull();
    expect(app.requests().at(-1)?.url).toBe(`${INVENTORY}/spools/7/history?limit=100&before=2`);
  });

  it("offers another try when the history cannot be read", async () => {
    const app = renderInventory([aLocalSpool()], {
      routes: { [HISTORY]: json({ detail: "server_error" }, 500) },
    });
    const dialog = await openHistory();
    const retry = await dialog.findByRole("button", { name: "Retry" });
    app.route({ [HISTORY]: json([aMovement()]) });

    await userEvent.click(retry);

    expect(await dialog.findByText("Added to the inventory")).toBeVisible();
  });
});
