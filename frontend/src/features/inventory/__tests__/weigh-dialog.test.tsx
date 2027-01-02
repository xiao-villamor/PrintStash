/**
 * Weighing decides the balance every later print relies on. The preview has to match what is
 * sent, an impossible reading is refused here, and a weight someone else just saved is reviewed.
 */
import "@testing-library/jest-dom/vitest";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { aLocalSpool } from "@/test-support/factories";
import { enter, INVENTORY, openFromRow, renderInventory, spoolRow } from "@/test-support/inventory";
import { json } from "@/test-support/render";

const WEIGH = `POST ${INVENTORY}/spools/7/weigh`;
const openWeigh = () => openFromRow(/Ocean PLA/, "Weigh");
type Dialog = Awaited<ReturnType<typeof openWeigh>>;
const save = (dialog: Dialog) => userEvent.click(dialog.getByRole("button", { name: "Save" }));

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("WeighSpoolDialog", () => {
  it("subtracts the empty spool from what the scale shows", async () => {
    const app = renderInventory([aLocalSpool()]);
    app.accept(WEIGH, aLocalSpool({ revision: 2, remaining_g: 625 }));
    const dialog = await openWeigh();
    await enter(dialog.getByLabelText("Gross weight (g)"), "825");
    await enter(dialog.getByLabelText("Reason"), "After a long print");
    expect(dialog.getByText("625 g")).toBeVisible();
    expect(dialog.getByText("-375 g")).toBeVisible();

    await save(dialog);

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(await spoolRow(/Ocean PLA/)).toHaveTextContent("625 g");
    expect(app.sent("POST")).toEqual([
      {
        url: `${INVENTORY}/spools/7/weigh`,
        body: {
          revision: 1,
          kind: "gross",
          grams: 825,
          reason: "After a long print",
          operation_id: expect.stringMatching(/^[0-9a-f]{32}$/),
        },
      },
    ]);
  });

  it.each([
    { choice: "Filament only", field: "Net weight (g)", value: "0", kind: "net", grams: 0 },
    { choice: "Correction", field: "Change (g)", value: "-20,5", kind: "adjust", grams: -20.5 },
  ])("records $choice", async ({ choice, field, value, kind, grams }) => {
    const app = renderInventory([aLocalSpool()]);
    app.accept(WEIGH, aLocalSpool({ revision: 2, remaining_g: 0 }));
    const dialog = await openWeigh();
    await userEvent.click(dialog.getByRole("radio", { name: choice }));
    await enter(dialog.getByLabelText(field), value);
    await enter(dialog.getByLabelText("Reason"), "Checked");

    await save(dialog);

    await waitFor(() => expect(app.sent("POST")).toHaveLength(1));
    expect(app.sent("POST")[0].body).toMatchObject({ kind, grams });
  });

  it("asks for the filament alone when the empty spool's weight is unknown", async () => {
    renderInventory([aLocalSpool({ tare_g: null })]);
    const dialog = await openWeigh();

    expect(dialog.queryByRole("radio", { name: "With the spool" })).toBeNull();
    expect(dialog.getByLabelText("Net weight (g)")).toBeVisible();
    expect(dialog.getByText(/edit the spool and add its tare/)).toBeVisible();
  });

  it.each([
    {
      choice: "With the spool",
      field: "Gross weight (g)",
      value: "199.999",
      message: /less than the empty spool \(200 g\)/,
    },
    {
      choice: "Filament only",
      field: "Net weight (g)",
      value: "-1",
      message: /zero or a positive/,
    },
    {
      choice: "Correction",
      field: "Change (g)",
      value: "-1000.001",
      message: /Only 1,000 g is left/,
    },
    { choice: "Correction", field: "Change (g)", value: "0", message: /other than zero/ },
  ])("refuses $value for $choice", async ({ choice, field, value, message }) => {
    const app = renderInventory([aLocalSpool()]);
    const dialog = await openWeigh();
    await userEvent.click(dialog.getByRole("radio", { name: choice }));
    await enter(dialog.getByLabelText(field), value);
    await enter(dialog.getByLabelText("Reason"), "Checked");

    await save(dialog);

    expect(dialog.getByLabelText(field)).toHaveAccessibleDescription(message);
    expect(app.sent("POST")).toEqual([]);
  });

  it("requires a reason", async () => {
    const app = renderInventory([aLocalSpool()]);
    const dialog = await openWeigh();
    await enter(dialog.getByLabelText("Gross weight (g)"), "825");

    await save(dialog);

    expect(dialog.getByText("Reason is required.")).toBeVisible();
    expect(app.sent("POST")).toEqual([]);
  });

  it("repeats the same operation after an unconfirmed save", async () => {
    const app = renderInventory([aLocalSpool()], {
      routes: { [WEIGH]: json({ detail: "server_error" }, 503) },
    });
    const dialog = await openWeigh();
    await enter(dialog.getByLabelText("Gross weight (g)"), "825");
    await enter(dialog.getByLabelText("Reason"), "Checked");
    await save(dialog);
    await dialog.findByText(/did not confirm the save/);
    app.accept(WEIGH, aLocalSpool({ revision: 2, remaining_g: 625 }));

    await save(dialog);

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const [first, second] = app.sent("POST");
    expect(second.body).toEqual(first.body);
  });

  it("reviews a newer balance before saving over it", async () => {
    const app = renderInventory([aLocalSpool()], {
      routes: { [WEIGH]: json({ detail: "spool_changed" }, 409) },
    });
    const dialog = await openWeigh();
    await enter(dialog.getByLabelText("Gross weight (g)"), "825");
    await enter(dialog.getByLabelText("Reason"), "Checked");
    app.changeElsewhere([aLocalSpool({ revision: 2, remaining_g: 700 })]);
    await save(dialog);

    await userEvent.click(await dialog.findByRole("button", { name: "Use the current weight" }));

    expect(dialog.getByText("700 g")).toBeVisible();
    expect(dialog.getByText("-75 g")).toBeVisible();
    app.accept(WEIGH, aLocalSpool({ revision: 3, remaining_g: 625 }));
    await save(dialog);
    await waitFor(() => expect(app.sent("POST")).toHaveLength(2));
    const [first, second] = app.sent("POST");
    expect(second.body.revision).toBe(2);
    expect(second.body.operation_id).not.toBe(first.body.operation_id);
  });

  it("discards a gross reading when the newer version has no tare", async () => {
    const app = renderInventory([aLocalSpool()], {
      routes: { [WEIGH]: json({ detail: "spool_changed" }, 409) },
    });
    const dialog = await openWeigh();
    await enter(dialog.getByLabelText("Gross weight (g)"), "825");
    await enter(dialog.getByLabelText("Reason"), "Checked");
    app.changeElsewhere([aLocalSpool({ revision: 2, tare_g: null })]);
    await save(dialog);

    await userEvent.click(await dialog.findByRole("button", { name: "Use the current weight" }));

    expect(dialog.getByLabelText("Net weight (g)")).toHaveValue("");
  });

  it("says that the spool was archived meanwhile", async () => {
    const app = renderInventory([aLocalSpool()], {
      routes: { [WEIGH]: json({ detail: "spool_changed" }, 409) },
    });
    const dialog = await openWeigh();
    await enter(dialog.getByLabelText("Gross weight (g)"), "825");
    await enter(dialog.getByLabelText("Reason"), "Checked");
    app.changeElsewhere([aLocalSpool({ revision: 2, archived: true })]);

    await save(dialog);

    expect(await dialog.findByText(/This spool is archived/)).toBeVisible();
  });
});
