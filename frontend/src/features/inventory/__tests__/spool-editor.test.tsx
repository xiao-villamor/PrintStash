/**
 * Registering and editing a roll. A repeated request must not register it twice, an edit never
 * touches its weight, and a draft survives every refusal.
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

const CREATE = `POST ${INVENTORY}/spools`;
const PATCH = `PATCH ${INVENTORY}/spools/7`;

afterEach(() => {
  vi.unstubAllGlobals();
});

async function openAdd() {
  await userEvent.click(await screen.findByRole("button", { name: "Add spool" }));
  return within(await screen.findByRole("dialog", { name: "Add spool" }));
}

type Dialog = Awaited<ReturnType<typeof openAdd>>;
const save = (dialog: Dialog) => userEvent.click(dialog.getByRole("button", { name: "Save" }));

async function fillRequired(dialog: Dialog) {
  await enter(dialog.getByLabelText("Name"), "Ocean PLA");
  await enter(dialog.getByLabelText("Material"), "PLA");
  await enter(dialog.getByLabelText("Starting weight (g)"), "1000");
}

describe("AddSpoolDialog", () => {
  it("reuses each name and type once without copying another roll's value", async () => {
    const specs = {
      price: null,
      diameter_mm: null,
      density_g_cm3: null,
      opened_on: null,
      purchased_on: null,
      lot: null,
      notes: null,
      extra: { Dry: "false" },
      extra_types: { Dry: "boolean" } as const,
    };
    renderInventory([
      aLocalSpool({ specifications: specs }),
      aLocalSpool({ id: 9, specifications: specs }),
      aLocalSpool({
        id: 10,
        specifications: { ...specs, extra: { Dry: "unknown" }, extra_types: {} },
      }),
    ]);
    const dialog = await openAdd();
    await userEvent.click(dialog.getByText("Filament and purchase details"));
    const picker = dialog.getByLabelText("Reuse field");
    expect(within(picker).getAllByRole("option")).toHaveLength(3);
    await userEvent.selectOptions(picker, "boolean:Dry");
    expect(dialog.getByLabelText("Field name")).toHaveValue("Dry");
    expect(dialog.getByLabelText("Value")).toHaveValue("");
    expect(dialog.queryByLabelText("Reuse field")).toBeNull();
    await userEvent.click(dialog.getByRole("button", { name: "Remove field" }));
    expect(dialog.getByLabelText("Reuse field")).toBeVisible();
  });

  it("replaces a suggested tare until the operator supplies a measurement", async () => {
    renderInventory([], {
      routes: {
        [`GET ${INVENTORY}`]: () =>
          json({
            source: "unconfigured",
            spools: [],
            manufacturers: [
              { id: "a", name: "A", revision: 1, tare_g: 155, notes: null },
              { id: "b", name: "B", revision: 1, tare_g: 0, notes: null },
            ],
          }),
      },
    });
    const dialog = await openAdd();
    const picker = dialog.getByLabelText(/Saved manufacturer/);
    const tare = dialog.getByLabelText(/Tare/);
    await userEvent.selectOptions(picker, "a");
    expect(tare).toHaveValue("155");
    await userEvent.selectOptions(picker, "b");
    expect(tare).toHaveValue("0");
    await enter(tare, "201");
    await userEvent.selectOptions(picker, "a");
    expect(tare).toHaveValue("201");
  });

  it("prices a partial-size roll from the profile until manually overridden", async () => {
    const app = renderInventory([], {
      routes: {
        "GET /api/v1/filament-profiles": () =>
          json([
            {
              id: 1,
              name: "Ocean PLA",
              material_type: "PLA",
              material_brand: "Prusament",
              diameter_mm: 1.75,
              density_g_cm3: 1.24,
              cost_per_kg: 22,
            },
          ]),
      },
    });
    app.accept(CREATE, aLocalSpool());
    const dialog = await openAdd();
    await userEvent.selectOptions(
      await dialog.findByRole("combobox", { name: /Filament profile/ }),
      "1",
    );
    await enter(dialog.getByLabelText("Starting weight (g)"), "500");
    await userEvent.click(dialog.getByText("Filament and purchase details"));
    const price = dialog.getByLabelText(/Purchase price/);
    expect(price).toHaveValue(11);
    await enter(price, "9");
    await enter(dialog.getByLabelText("Starting weight (g)"), "750");
    await save(dialog);
    await spoolRow(/Ocean PLA/);
    expect(app.sent("POST")[0].body).toMatchObject({
      name: "Ocean PLA",
      material: "PLA",
      vendor: "Prusament",
      specifications: { price: 9, diameter_mm: 1.75, density_g_cm3: 1.24 },
    });
  });
  it("keeps the original opening date off a duplicate", async () => {
    const specs = {
      price: 0,
      diameter_mm: 2,
      density_g_cm3: 1.25,
      opened_on: "2025-01-21",
      purchased_on: null,
      lot: "B12",
      notes: null,
      extra: { Finish: "Satin", Dry: "false", Due: "2028-02-29" },
      extra_types: { Dry: "boolean", Due: "date" } as const,
    };
    const app = renderInventory([aLocalSpool({ specifications: specs })]);
    app.accept(CREATE, aLocalSpool({ id: 9, name: "New PLA" }));
    await openFromMenu("Ocean PLA", "Duplicate");
    const dialog = within(await screen.findByRole("dialog"));
    await userEvent.click(dialog.getByText("Filament and purchase details"));
    expect(dialog.getByDisplayValue("Satin")).toBeVisible();
    expect(dialog.getByDisplayValue("No")).toHaveValue("false");
    expect(dialog.getByDisplayValue("2028-02-29")).toHaveAttribute("type", "date");
    await save(dialog);
    await spoolRow(/New PLA/);
    expect(app.sent("POST")[0].body).toMatchObject({
      specifications: { ...specs, opened_on: null },
    });
  });
  it("starts a duplicate at full weight with its own opening balance", async () => {
    const app = renderInventory([aLocalSpool({ remaining_g: 50 })]);
    app.accept(CREATE, aLocalSpool({ id: 9, name: "New PLA" }));
    await openFromMenu("Ocean PLA", "Duplicate");
    const dialog = within(await screen.findByRole("dialog"));
    await enter(dialog.getByLabelText("Name"), "New PLA");
    await save(dialog);
    await spoolRow(/New PLA/);
    expect(app.sent("POST")[0].body).toMatchObject({
      name: "New PLA",
      remaining_g: 1000,
      initial_g: 1000,
      tare_g: 200,
      material: "PLA",
    });
  });

  it("registers a partly used roll", async () => {
    const app = renderInventory([]);
    app.accept(CREATE, aLocalSpool({ remaining_g: 640.5 }));
    const dialog = await openAdd();
    await fillRequired(dialog);
    await enter(dialog.getByLabelText(/Manufacturer/), "Prusament");
    await enter(dialog.getByLabelText(/Storage location/), "Shelf A");
    await enter(dialog.getByLabelText(/Tare/), "200");
    await enter(dialog.getByLabelText("Remaining weight (g)"), "640,5");

    await save(dialog);

    expect(await spoolRow(/Ocean PLA/)).toHaveTextContent("640.5 g");
    expect(app.sent("POST")).toEqual([
      {
        url: `${INVENTORY}/spools`,
        body: {
          name: "Ocean PLA",
          material: "PLA",
          color_hex: null,
          vendor: "Prusament",
          location: "Shelf A",
          tare_g: 200,
          initial_g: 1000,
          remaining_g: 640.5,
          operation_id: expect.stringMatching(/^[0-9a-f]{32}$/),
        },
      },
    ]);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("assumes a new roll until the remaining weight is changed", async () => {
    const app = renderInventory([]);
    app.accept(CREATE, aLocalSpool());
    const dialog = await openAdd();
    await fillRequired(dialog);

    expect(dialog.getByLabelText("Remaining weight (g)")).toHaveValue("1000");
    await save(dialog);

    await spoolRow(/Ocean PLA/);
    expect(app.sent("POST")[0].body).toMatchObject({ remaining_g: 1000, tare_g: null });
  });

  it("names every missing field without sending anything", async () => {
    const app = renderInventory([]);
    const dialog = await openAdd();

    await save(dialog);

    expect(dialog.getByText("Name is required.")).toBeVisible();
    expect(dialog.getByText("Material is required.")).toBeVisible();
    expect(dialog.getByText("Starting weight (g) is required.")).toBeVisible();
    expect(dialog.getByLabelText("Name")).toHaveFocus();
    expect(app.sent("POST")).toEqual([]);
  });

  it.each([
    { field: "Remaining weight (g)", value: "1000.001", message: /more than the starting weight/ },
    { field: "Starting weight (g)", value: "0", message: /above zero/ },
    { field: "Starting weight (g)", value: "1000000.001", message: /more than 1,000,000 g/ },
    { field: "Starting weight (g)", value: "1.0005", message: /at most three decimals/ },
    { field: "Starting weight (g)", value: "one kilo", message: /weight in grams/ },
  ])("refuses $value as $field", async ({ field, value, message }) => {
    const app = renderInventory([]);
    const dialog = await openAdd();
    await fillRequired(dialog);
    await enter(dialog.getByLabelText(field), value);

    await save(dialog);

    expect(dialog.getByLabelText(field)).toHaveAccessibleDescription(message);
    expect(app.sent("POST")).toEqual([]);
  });

  it("repeats the same operation after an unconfirmed save", async () => {
    const app = renderInventory([], {
      routes: { [CREATE]: () => Promise.reject(new TypeError("Failed to fetch")) },
    });
    const dialog = await openAdd();
    await fillRequired(dialog);
    await save(dialog);
    expect(await dialog.findByText(/did not confirm the save/)).toBeVisible();
    app.accept(CREATE, aLocalSpool());

    await save(dialog);

    await spoolRow(/Ocean PLA/);
    const [first, second] = app.sent("POST");
    expect(second.body).toEqual(first.body);
  });

  it("keeps the operation ID when the unconfirmed draft changes", async () => {
    const app = renderInventory([], {
      routes: { [CREATE]: () => Promise.reject(new TypeError("Failed to fetch")) },
    });
    const dialog = await openAdd();
    await fillRequired(dialog);
    await save(dialog);
    expect(await dialog.findByText(/did not confirm the save/)).toBeVisible();
    await enter(dialog.getByLabelText("Name"), "Revised PLA");

    await save(dialog);

    await dialog.findByText(/did not confirm the save/);
    const [first, second] = app.sent("POST");
    expect(second.body).toEqual({ ...first.body, name: "Revised PLA" });
  });

  it("explains why Spoolman refuses a local roll", async () => {
    renderInventory([], {
      routes: { [CREATE]: json({ detail: "spoolman_inventory_active" }, 409) },
    });
    const dialog = await openAdd();
    await fillRequired(dialog);

    await save(dialog);

    expect(await dialog.findByText(/Spoolman already keeps the spools/)).toBeVisible();
    expect(dialog.getByLabelText("Name")).toHaveValue("Ocean PLA");
  });
});

describe("EditSpoolDialog", () => {
  async function openEdit() {
    await openFromMenu("Ocean PLA", "Edit");
    return within(await screen.findByRole("dialog", { name: "Edit spool" }));
  }

  it("changes the details without sending a weight", async () => {
    const app = renderInventory([aLocalSpool({ revision: 3 })]);
    app.accept(PATCH, aLocalSpool({ revision: 4, location: null }));
    const dialog = await openEdit();
    await userEvent.clear(dialog.getByLabelText(/Storage location/));
    await userEvent.click(dialog.getByRole("button", { name: "Clear color" }));

    await save(dialog);

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(app.sent("PATCH")).toEqual([
      {
        url: `${INVENTORY}/spools/7`,
        body: {
          revision: 3,
          name: "Ocean PLA",
          material: "PLA",
          color_hex: null,
          vendor: "Prusament",
          location: null,
          tare_g: 200,
        },
      },
    ]);
  });

  it("keeps the draft until the newer version is loaded", async () => {
    const app = renderInventory([aLocalSpool()], {
      routes: { [PATCH]: json({ detail: "spool_changed" }, 409) },
    });
    const dialog = await openEdit();
    await enter(dialog.getByLabelText("Name"), "My name");
    const newer = aLocalSpool({ revision: 2, name: "Their name" });
    app.changeElsewhere([newer]);
    await save(dialog);
    const load = await dialog.findByRole("button", { name: "Load the current details" });
    expect(dialog.getByLabelText("Name")).toHaveValue("My name");
    expect(dialog.getByRole("button", { name: "Save" })).toBeDisabled();

    await userEvent.click(load);
    expect(dialog.getByLabelText("Name")).toHaveValue("Their name");
    app.accept(PATCH, { ...newer, revision: 3 });
    await save(dialog);

    await waitFor(() => expect(app.sent("PATCH")).toHaveLength(2));
    expect(app.sent("PATCH")[1].body).toMatchObject({ revision: 2, name: "Their name" });
  });
});
