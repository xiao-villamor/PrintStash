/**
 * The page of an installation that keeps its own spools. It must separate an empty stock, a
 * filtered-out one and a failed read, and archiving must never act on a spool someone changed.
 */
import "@testing-library/jest-dom/vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { aLocalSpool } from "@/test-support/factories";
import {
  enter,
  INVENTORY,
  openFromMenu,
  renderInventory,
  spoolRow,
} from "@/test-support/inventory";
import { json } from "@/test-support/render";

const PATCH = `PATCH ${INVENTORY}/spools/7`;

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("LocalInventory", () => {
  it("blocks import if Spoolman was connected after opening Materials", async () => {
    const app = renderInventory([], {
      routes: {
        [`POST ${INVENTORY}/import/spoolman/preview`]: () =>
          json({
            new: 1,
            archived: 0,
            active_grams: 200,
            unchanged: 0,
            conflicts: [],
            feeds: [],
          }),
      },
    });
    await userEvent.click(await screen.findByRole("button", { name: "Import from Spoolman" }));
    const dialog = within(await screen.findByRole("dialog"));
    await userEvent.upload(
      dialog.getByLabelText("Spoolman JSON file"),
      new File(['[{"id":1}]'], "snapshot.json", { type: "application/json" }),
    );
    expect(await dialog.findByText(/No saved printer feeds/)).toBeVisible();
    expect(dialog.getByRole("button", { name: "Import (0)" })).toBeDisabled();
    expect(app.sent("POST")).toHaveLength(1);
  });

  it("keeps malformed files out of the import request", async () => {
    const app = renderInventory([]);
    await userEvent.click(await screen.findByRole("button", { name: "Import from Spoolman" }));
    const dialog = within(await screen.findByRole("dialog"));
    await userEvent.upload(
      dialog.getByLabelText("Spoolman JSON file"),
      new File(["{}"], "snapshot.json", { type: "application/json" }),
    );
    expect(await dialog.findByText(/Choose a JSON list/)).toBeVisible();
    expect(dialog.getByRole("button", { name: "Import (0)" })).toBeDisabled();
    expect(app.sent("POST")).toHaveLength(0);
  });

  it("totals only matching stock in each material group", async () => {
    renderInventory([
      aLocalSpool({ remaining_g: 125 }),
      aLocalSpool({ id: 9, name: "Satin", remaining_g: 275, location: "Dry box" }),
      aLocalSpool({ id: 10, name: "Ice", material: "PETG", remaining_g: 10 }),
    ]);
    await spoolRow(/Ocean PLA/);
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Group by" }), "material");
    expect(screen.getByRole("rowheader", { name: /PLA.*400 g/ })).toBeVisible();
    await userEvent.selectOptions(
      screen.getByRole("combobox", { name: "Storage location" }),
      "Dry box",
    );
    expect(screen.getByRole("rowheader", { name: /PLA.*275 g/ })).toBeVisible();
    expect(screen.queryByText("Ice")).toBeNull();
    await enter(screen.getByRole("searchbox"), "Ocean");
    expect(screen.queryByRole("rowheader")).toBeNull();
  });
  it("clears a filtered search", async () => {
    renderInventory([aLocalSpool(), aLocalSpool({ id: 9, name: "Satin", material: "PETG" })]);
    await spoolRow(/Ocean PLA/);
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Material" }), "PETG");
    await enter(screen.getByRole("searchbox"), "Satin");
    expect(screen.getByRole("status")).toHaveTextContent("Showing 1 of 2");
    await userEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(screen.getByRole("searchbox")).toHaveValue("");
    expect(screen.getByRole("searchbox")).toHaveFocus();
    expect(await spoolRow(/Ocean PLA/)).toBeVisible();
  });

  it("returns keyboard focus to Manage on Escape", async () => {
    renderInventory([aLocalSpool()]);
    const manage = await screen.findByRole("button", { name: "Manage" });
    await userEvent.click(manage);
    await waitFor(() =>
      expect(screen.getByRole("menuitem", { name: "Manufacturers" })).toHaveFocus(),
    );
    await userEvent.keyboard("{ArrowDown}");
    expect(screen.getByRole("menuitem", { name: "Custom fields" })).toHaveFocus();
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(manage).toHaveFocus());
  });

  it("shows what is left on each spool", async () => {
    renderInventory([aLocalSpool({ remaining_g: 625 })]);

    const row = await spoolRow(/Ocean PLA/);
    expect(within(row).getByText("625 g")).toBeVisible();
    expect(within(row).getByRole("meter", { name: "Filament left" })).toHaveAttribute(
      "aria-valuenow",
      "63",
    );
  });

  it("never substitutes another roll for a missing label", async () => {
    renderInventory([aLocalSpool()], { at: "/materials?roll=missing" });
    expect(await screen.findByText("This label does not match a local spool.")).toBeVisible();
    expect(screen.queryByText("Ocean PLA")).toBeNull();
  });

  it("finds a spool by its storage location", async () => {
    renderInventory([
      aLocalSpool(),
      aLocalSpool({ id: 8, name: "Galaxy PETG", location: "Dry box" }),
    ]);
    await spoolRow(/Ocean PLA/);

    await enter(screen.getByRole("searchbox", { name: "Search spools" }), "dry box");

    expect(screen.getByRole("row", { name: /Galaxy PETG/ })).toBeVisible();
    expect(screen.queryByRole("row", { name: /Ocean PLA/ })).toBeNull();
  });

  it("lists the spools running low from a Home link", async () => {
    renderInventory(
      [
        aLocalSpool({ remaining_g: 151 }),
        aLocalSpool({ id: 8, name: "Nearly out", remaining_g: 150 }),
      ],
      { at: "/materials?stock=low" },
    );

    expect(await spoolRow(/Nearly out/)).toBeVisible();
    expect(screen.queryByRole("row", { name: /Ocean PLA/ })).toBeNull();
  });

  it("keeps archived spools out of the current stock", async () => {
    renderInventory([aLocalSpool(), aLocalSpool({ id: 8, name: "Old ABS", archived: true })]);
    await spoolRow(/Ocean PLA/);
    expect(screen.queryByRole("row", { name: /Old ABS/ })).toBeNull();

    await userEvent.click(screen.getByRole("radio", { name: "Archived 1" }));

    const row = await spoolRow(/Old ABS/);
    expect(within(row).queryByRole("button", { name: "Weigh" })).toBeNull();
  });

  it("archives a spool at the revision shown", async () => {
    const app = renderInventory([aLocalSpool({ revision: 4 })]);
    app.accept(PATCH, aLocalSpool({ revision: 5, archived: true }));

    await openFromMenu("Ocean PLA", "Archive");

    expect(await screen.findByText("All your spools are archived.")).toBeVisible();
    expect(app.sent("PATCH")).toEqual([
      { url: `${INVENTORY}/spools/7`, body: { revision: 4, archived: true } },
    ]);
    expect(screen.getByRole("heading", { name: "Spool inventory" })).toHaveFocus();
  });

  it("restores an archived spool", async () => {
    const app = renderInventory([aLocalSpool({ revision: 5, archived: true })], {
      at: "/materials?stock=archived",
    });
    app.accept(PATCH, aLocalSpool({ revision: 6 }));

    await userEvent.click(
      within(await spoolRow(/Ocean PLA/)).getByRole("button", { name: "Restore" }),
    );

    expect(await screen.findByText("No archived spools.")).toBeVisible();
    expect(app.sent("PATCH")[0].body).toEqual({ revision: 5, archived: false });
  });

  it("refreshes a spool someone changed instead of archiving it", async () => {
    const app = renderInventory([aLocalSpool()], {
      routes: { [PATCH]: json({ detail: "spool_changed" }, 409) },
    });
    await spoolRow(/Ocean PLA/);
    app.changeElsewhere([aLocalSpool({ revision: 2, remaining_g: 400 })]);

    await openFromMenu("Ocean PLA", "Archive");

    expect(await screen.findByText(/This spool changed somewhere else/)).toBeVisible();
    expect(await screen.findByText("400 g")).toBeVisible();
  });

  it("recovers from a failed first read", async () => {
    const app = renderInventory([aLocalSpool()], {
      routes: { [`GET ${INVENTORY}`]: json({ detail: "server_error" }, 500) },
    });
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Couldn't load your spools.");
    expect(screen.queryByText("No spools yet")).toBeNull();
    expect(screen.queryByRole("button", { name: "Add spool" })).toBeNull();

    app.route({ [`GET ${INVENTORY}`]: json({ source: "local", spools: [aLocalSpool()] }) });
    await userEvent.click(within(alert).getByRole("button", { name: "Retry" }));

    expect(await spoolRow(/Ocean PLA/)).toBeVisible();
  });

  it("marks the stock it still shows as out of date when a later read fails", async () => {
    const app = renderInventory([aLocalSpool()]);
    await spoolRow(/Ocean PLA/);
    app.route({ [`GET ${INVENTORY}`]: json({ detail: "server_error" }, 500) });

    await app.client.invalidateQueries({ queryKey: ["inventory"] });

    expect(await screen.findByText("Out of date")).toBeVisible();
    expect(screen.getByRole("row", { name: /Ocean PLA/ })).toBeVisible();
  });

  it("speaks the reader's language", async () => {
    renderInventory([aLocalSpool()], { locale: "es" });

    expect(
      await screen.findByRole("button", { name: "Añadir bobina" }, { timeout: 5000 }),
    ).toBeVisible();
    await waitFor(() => expect(screen.getByRole("button", { name: "Pesar" })).toBeVisible());
  });
});
