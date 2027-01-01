/** A conflicting edit leaves the entered costing inputs available for review. */
import "@testing-library/jest-dom/vitest";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, onTestFinished } from "vitest";
import { ProductionCosting } from "@/components/model-detail/production-costing";
import {
  aMetadata,
  aModelPrintJob,
  anEditingBase,
  aPrinter,
  aRevision,
} from "@/test-support/factories";
import { json, renderApp, type RouteTable } from "@/test-support/render";
import type { ModelPrintJobRead, PrinterRead } from "@/types";
import type { ArtifactBudgetQuote, ArtifactCostingRead } from "@/types/production-costing";

describe("ProductionCosting", () => {
  it("labels the empty cost estimate consistently", () => {
    renderApp(
      <ProductionCosting
        modelId={1}
        files={[]}
        initialFileId={null}
        jobs={[]}
        canEdit
        admin={false}
      />,
    );

    expect(screen.getByRole("heading", { name: "Cost estimate" })).toBeVisible();
    expect(
      screen.getByText("Add an STL or G-code file to estimate production costs."),
    ).toBeVisible();
  });

  it("renders an empty production breakdown for a zero-cost estimate", async () => {
    const receipt: ArtifactCostingRead = {
      ...anEditingBase(),
      currency: "USD",
      pricing_defaults: { margin_percent: 0, tax_percent: 0 },
      estimate: {
        currency: "USD",
        pieces: 1,
        print_minutes: 20,
        materials: [{ name: "PLA", grams: 20, cost_per_kg: 0, spool_id: null }],
        printer: null,
        pricing: { margin_percent: 0, tax_percent: 0 },
      },
      costs: {
        material: 0,
        amortization: 0,
        maintenance: 0,
        electricity: 0,
        extra: 0,
        reprints: 0,
        production: 0,
        price_before_tax: 0,
        profit: 0,
        tax: 0,
        final_price: 0,
      },
    };
    renderApp(
      <ProductionCosting
        modelId={1}
        files={[aRevision()]}
        initialFileId={1}
        jobs={[]}
        canEdit={false}
        admin={false}
      />,
      { routes: { "GET /api/v1/files/1/production-cost": json(receipt) } },
    );

    const summary = within(await screen.findByLabelText("Cost per piece"));
    expect(summary.getByText("Final price")).toBeVisible();
    expect(summary.queryByText(/NaN/)).not.toBeInTheDocument();
  });

  it("offers the estimate form at once without saving anything", async () => {
    const receipt: ArtifactCostingRead = {
      ...anEditingBase(),
      currency: "USD",
      pricing_defaults: { margin_percent: 18.5, tax_percent: 7.25 },
      estimate: null,
      costs: null,
    };
    const view = renderApp(
      <ProductionCosting
        modelId={1}
        files={[aRevision()]}
        initialFileId={1}
        jobs={[]}
        canEdit
        admin={false}
      />,
      { routes: { "GET /api/v1/files/1/production-cost": json(receipt) } },
    );

    const form = within(await screen.findByRole("form", { name: "Production estimate" }));
    expect(form.getByRole("button", { name: "Save estimate" })).toBeVisible();
    expect(form.getByRole("link", { name: "Manage profiles" })).toHaveAttribute(
      "href",
      "/profiles?tab=printers",
    );
    expect(form.queryByRole("button", { name: "Save pricing template" })).toBeNull();
    expect(form.getByLabelText("Estimated time per print")).not.toBeVisible();
    expect(form.queryByLabelText("Tax (%)")).not.toBeInTheDocument();
    expect(form.queryByLabelText("Profit margin (%)")).not.toBeInTheDocument();
    expect(form.queryByRole("combobox", { name: "Pricing template" })).not.toBeInTheDocument();
    expect(screen.getByText("No production estimate saved for this artifact.")).toBeVisible();
    expect(view.requestsWithMethod("PUT")).toHaveLength(0);
  });

  it("uses vault pricing for an unsaved estimate", async () => {
    renderApp(
      <ProductionCosting
        modelId={1}
        files={[
          aRevision({ metadata: aMetadata({ filament_weight_g: 100, estimated_time_s: 3600 }) }),
        ]}
        initialFileId={1}
        jobs={[]}
        canEdit
        admin={false}
      />,
      {
        routes: {
          "GET /api/v1/files/1/production-cost": json({
            ...anEditingBase(),
            currency: "USD",
            pricing_defaults: { margin_percent: 20, tax_percent: 10 },
            estimate: null,
            costs: null,
            slicer_filament_cost: 2,
          }),
        },
      },
    );

    const summary = within(await screen.findByLabelText("Cost per piece"));
    expect(summary.getByText("$2.75")).toBeVisible();
    expect(summary.getByText("Tax (10%)")).toBeVisible();
    expect(summary.getByText("$2.00 to make · $0.50 profit per piece")).toBeVisible();
  });

  it("lets an editor apply an updated printer failure rate to a saved estimate", async () => {
    const user = userEvent.setup();
    const expenses = {
      acquisition_cost: 1000,
      lifetime_hours: 1000,
      lifetime_maintenance: 0,
      power_watts: 0,
      electricity_per_kwh: 0,
      extra_per_hour: 0,
      failure_rate_percent: 0,
    };
    const receipt: ArtifactCostingRead = {
      ...anEditingBase(),
      currency: "USD",
      pricing_defaults: { margin_percent: 35, tax_percent: 30 },
      estimate: {
        currency: "USD",
        pieces: 2,
        print_minutes: 120,
        materials: [{ name: "PLA", grams: 200, cost_per_kg: 40, spool_id: null }],
        printer: { name: "Workshop", expenses },
        pricing: { margin_percent: 20, tax_percent: 10 },
      },
      costs: {
        material: 4,
        amortization: 1,
        maintenance: 0,
        electricity: 0,
        extra: 0,
        reprints: 0,
        production: 5,
        price_before_tax: 6.25,
        profit: 1.25,
        tax: 0.625,
        final_price: 6.875,
      },
    };
    const view = renderApp(
      <ProductionCosting
        modelId={1}
        files={[aRevision()]}
        initialFileId={1}
        jobs={[]}
        canEdit
        admin={false}
      />,
      {
        routes: {
          "GET /api/v1/files/1/production-cost": json(receipt),
          "GET /api/v1/printer-profiles": json([
            {
              id: 1,
              name: "Workshop",
              expenses: { ...expenses, failure_rate_percent: 20 },
            },
          ]),
        },
      },
    );

    const apply = await screen.findByRole("button", { name: "Apply current printer costs" });
    const summary = within(screen.getByLabelText("Cost per piece"));
    expect(summary.getByText("Tax (10%)")).toBeVisible();
    expect(summary.queryByText("Expected reprints")).toBeNull();
    await user.click(apply);

    expect(summary.getByText("Expected reprints")).toBeVisible();
    expect(summary.getByText("$6.25 to make · $1.56 profit per piece")).toBeVisible();
    expect(summary.getByText("$0.78")).toBeVisible();
    expect(summary.getByText("Tax (10%)")).toBeVisible();
    expect(summary.getByText("$8.59")).toBeVisible();
    expect(apply).not.toBeInTheDocument();
    expect(view.requestsWithMethod("PUT")).toHaveLength(0);
  });

  it.each([
    {
      name: "uses a unique preset ahead of the embedded rate",
      profiles: [{ id: 1, name: "Generic PLA", cost_per_kg: 20 }],
      embedded: 1,
      rate: 20,
      total: "$3.00",
    },
    {
      name: "falls back to the embedded rate when presets are ambiguous",
      profiles: [
        { id: 1, name: "Generic PLA", cost_per_kg: 20 },
        { id: 2, name: "generic pla", cost_per_kg: 30 },
      ],
      embedded: 1,
      rate: 10,
      total: "$2.00",
    },
    {
      name: "requires a price when no rate is available",
      profiles: [],
      embedded: null,
      rate: null,
      total: null,
    },
    {
      name: "uses the embedded total for a multi-filament print",
      profiles: [{ id: 1, name: "Generic PLA", cost_per_kg: 20 }],
      embedded: 1,
      multipleFilaments: true,
      rate: 10,
      total: "$2.00",
    },
  ])("$name", async ({ profiles, embedded, multipleFilaments, rate, total }) => {
    renderApp(
      <ProductionCosting
        modelId={1}
        files={[
          aRevision({
            metadata: aMetadata({
              estimated_time_s: 3600,
              filament_weight_g: 100,
              material_type: "PLA",
              material_brand: "Generic",
              printer_model: "Workshop",
            }),
          }),
        ]}
        initialFileId={1}
        jobs={[]}
        canEdit
        admin={false}
      />,
      {
        routes: {
          "GET /api/v1/files/1/production-cost": json({
            ...anEditingBase(),
            estimate: null,
            costs: null,
            currency: "USD",
            slicer_filament_cost: embedded,
            multiple_filaments: multipleFilaments ?? false,
          }),
          "GET /api/v1/filament-profiles": json(profiles),
          "GET /api/v1/printer-profiles": json([
            {
              id: 5,
              name: "Workshop",
              expenses: {
                acquisition_cost: 100,
                lifetime_hours: 100,
                lifetime_maintenance: 0,
                power_watts: 0,
                electricity_per_kwh: 0,
                extra_per_hour: 0,
                failure_rate_percent: 0,
              },
            },
          ]),
          "GET /api/v1/pricing-templates": json([]),
        },
      },
    );

    const form = within(await screen.findByRole("form", { name: "Production estimate" }));
    await waitFor(() => expect(form.getByLabelText("Printer or cost profile")).toHaveValue("5"));
    const price = form.getByLabelText("Cost per kg (USD)");
    await waitFor(() => expect(price).toHaveValue(rate));
    const save = form.getByRole("button", { name: "Save estimate" });
    expect(save).toHaveProperty("disabled", total === null);
    if (total === null) return;
    const finalPrice = () =>
      within(
        within(screen.getByLabelText("Cost per piece")).getByText("Final price").parentElement!,
      );
    expect(finalPrice().getByText(total)).toBeVisible();
    const user = userEvent.setup();
    await user.clear(price);
    expect(save).toBeDisabled();
    await user.type(price, "40");
    expect(finalPrice().getByText("$5.00")).toBeVisible();
    await user.selectOptions(form.getByLabelText("Printer or cost profile"), "");
    expect(finalPrice().getByText("$4.00")).toBeVisible();
  });

  describe("printer assignment", () => {
    const previousPrinter = aPrinter({
      id: 12,
      name: "Lab printer",
      model_name: "MK4",
      cost_profile_id: 5,
    });
    const otherPrinter = aPrinter({
      id: 13,
      name: "Spare printer",
      model_name: "MK4",
      cost_profile_id: 5,
    });
    const unlinked = aPrinter({ id: 14, name: "Unlinked printer", model_name: "MK4" });
    const expenses = {
      acquisition_cost: 100,
      lifetime_hours: 100,
      lifetime_maintenance: 0,
      power_watts: 0,
      electricity_per_kwh: 0,
      extra_per_hour: 0,
      failure_rate_percent: 0,
    };

    function openEstimate(printers: PrinterRead[], jobs: ModelPrintJobRead[] = []) {
      renderApp(
        <ProductionCosting
          modelId={1}
          files={[aRevision({ id: 2, metadata: aMetadata({ printer_model: "MK4" }) })]}
          initialFileId={2}
          jobs={jobs}
          canEdit
          admin
        />,
        {
          routes: {
            "GET /api/v1/files/2/production-cost": json({
              ...anEditingBase(),
              currency: "USD",
              estimate: null,
              costs: null,
            }),
            "GET /api/v1/printers": json(printers),
            "GET /api/v1/printer-profiles": json([
              { id: 5, name: "Workshop", printer_model: "MK4", expenses },
            ]),
            "GET /api/v1/filament-profiles": json([]),
            "GET /api/v1/pricing-templates": json([]),
          },
        },
      );
    }

    it("prefers the linked printer recorded for the current revision", async () => {
      openEstimate(
        [previousPrinter, otherPrinter],
        [
          aModelPrintJob({ file_id: 1, state: "completed", printer_id: otherPrinter.id }),
          aModelPrintJob({ file_id: 2, state: "completed", printer_id: previousPrinter.id }),
        ],
      );
      const field = await screen.findByRole("combobox", { name: "Printer or cost profile" });
      await waitFor(() => expect(field).toHaveValue("printer-12"));
    });

    it("selects the unique linked printer matching the G-code", async () => {
      openEstimate([previousPrinter, unlinked]);
      const field = await screen.findByRole("combobox", { name: "Printer or cost profile" });
      await waitFor(() => expect(field).toHaveValue("printer-12"));
      expect(within(field).queryByRole("option", { name: "Unlinked printer" })).toBeNull();
    });

    it("keeps a recorded unlinked printer distinct from another machine of the same model", async () => {
      openEstimate(
        [previousPrinter, unlinked],
        [aModelPrintJob({ file_id: 2, state: "completed", printer_id: unlinked.id })],
      );
      const field = await screen.findByRole("combobox", { name: "Printer or cost profile" });
      await within(field).findByRole("option", { name: "Lab printer" });
      expect(field).toHaveValue("5");
    });

    it("asks for a choice when linked printers match the same model", async () => {
      openEstimate([
        previousPrinter,
        otherPrinter,
        aPrinter({ id: 15, name: "No usable profile", model_name: "MK4", cost_profile_id: 6 }),
      ]);
      const field = await screen.findByRole("combobox", { name: "Printer or cost profile" });
      await within(field).findByRole("option", { name: "Spare printer" });
      expect(field).toHaveValue("");
      expect(within(field).queryByRole("option", { name: "No usable profile" })).toBeNull();
      await userEvent.setup().selectOptions(field, "printer-13");
      expect(field).toHaveValue("printer-13");
      expect(screen.getByText("Machine costs from Workshop.")).toBeVisible();
    });
  });

  it("keeps manual inputs when returning to the cost sources", async () => {
    renderApp(
      <ProductionCosting
        modelId={1}
        files={[aRevision({ id: 2 })]}
        initialFileId={2}
        jobs={[]}
        canEdit
        admin={false}
      />,
      {
        routes: {
          "GET /api/v1/files/2/production-cost": json({
            ...anEditingBase(),
            currency: "USD",
            estimate: null,
            costs: null,
          }),
          "GET /api/v1/printer-profiles": json([]),
          "GET /api/v1/filament-profiles": json([]),
          "GET /api/v1/pricing-templates": json([]),
        },
      },
    );
    const form = within(await screen.findByRole("form", { name: "Production estimate" }));
    const user = userEvent.setup();
    expect(form.queryByRole("combobox", { name: "Pricing template" })).toBeNull();
    expect(form.getByRole("combobox", { name: "Printer or cost profile" })).toBeDisabled();
    await user.click(form.getByRole("button", { name: "Edit inputs" }));
    const pieces = form.getByRole("spinbutton", { name: "Pieces per print" });
    await user.clear(pieces);
    await user.type(pieces, "5");
    expect(form.queryByRole("combobox", { name: "Printer or cost profile" })).toBeNull();
    await user.click(form.getByRole("button", { name: "Cost sources" }));
    await user.click(form.getByRole("button", { name: "Edit inputs" }));
    expect(form.getByRole("spinbutton", { name: "Pieces per print" })).toHaveValue(5);
  });

  describe("a file whose analysis ends with the estimate open", () => {
    function Analysed() {
      const [ended, setEnded] = useState(false);
      return (
        <>
          <button type="button" onClick={() => setEnded(true)}>
            End analysis
          </button>
          <ProductionCosting
            modelId={1}
            files={[
              aRevision({
                metadata: ended
                  ? aMetadata({ filament_weight_g: 6.8, estimated_time_s: 3600 })
                  : null,
              }),
            ]}
            initialFileId={1}
            jobs={[]}
            canEdit
            admin={false}
          />
        </>
      );
    }

    async function openInputs() {
      renderApp(<Analysed />, {
        routes: {
          "GET /api/v1/files/1/production-cost": json({
            ...anEditingBase(),
            currency: "USD",
            estimate: null,
            costs: null,
          }),
          "GET /api/v1/printer-profiles": json([]),
          "GET /api/v1/filament-profiles": json([]),
        },
      });
      const user = userEvent.setup();
      await user.click(await screen.findByRole("button", { name: "Edit inputs" }));
      return user;
    }

    it("keeps what the reader already typed", async () => {
      const user = await openInputs();
      await user.type(screen.getByLabelText("Filament per print"), "100");

      await user.click(screen.getByRole("button", { name: "End analysis" }));

      expect(screen.getByLabelText("Filament per print")).toHaveValue(100);
      expect(screen.getByLabelText("Filament per print")).toBeVisible();
    });

    it("fills the time the reader left empty beside what they typed", async () => {
      const user = await openInputs();
      await user.type(screen.getByLabelText("Filament per print"), "100");

      await user.click(screen.getByRole("button", { name: "End analysis" }));

      expect(screen.getByLabelText("Estimated time per print")).toHaveValue(60);
      expect(screen.getByLabelText("Filament per print")).toHaveValue(100);
    });

    it("fills the filament the reader left empty beside a typed time", async () => {
      const user = await openInputs();
      await user.type(screen.getByLabelText("Estimated time per print"), "45");

      await user.click(screen.getByRole("button", { name: "End analysis" }));

      expect(screen.getByLabelText("Estimated time per print")).toHaveValue(45);
      expect(screen.getByLabelText("Filament per print")).toHaveValue(6.8);
    });

    it("fills untouched inputs in place", async () => {
      const user = await openInputs();

      await user.click(screen.getByRole("button", { name: "End analysis" }));

      expect(screen.getByLabelText("Filament per print")).toHaveValue(6.8);
      expect(screen.getByLabelText("Filament per print")).toBeVisible();
    });
  });

  it("shows cost sources that failed to load as an error with Retry, not as none", async () => {
    const app = renderApp(
      <ProductionCosting
        modelId={1}
        files={[aRevision({ id: 2 })]}
        initialFileId={2}
        jobs={[]}
        canEdit
        admin={false}
      />,
      {
        routes: {
          "GET /api/v1/files/2/production-cost": json({
            ...anEditingBase(),
            currency: "USD",
            estimate: null,
            costs: null,
          }),
          "GET /api/v1/printer-profiles": json({ detail: "boom" }, 500),
          "GET /api/v1/filament-profiles": json([]),
          "GET /api/v1/pricing-templates": json([]),
        },
      },
    );
    const form = within(await screen.findByRole("form", { name: "Production estimate" }));

    expect(await form.findByText("Couldn't load some cost sources.")).toBeInTheDocument();

    app.route({
      "GET /api/v1/printer-profiles": json([
        {
          id: 5,
          name: "Workshop MK4",
          printer_model: null,
          nozzle_diameter_mm: null,
          expenses: { power_watts: 120 },
        },
      ]),
    });
    await userEvent.setup().click(form.getByRole("button", { name: "Retry" }));

    await waitFor(() => expect(form.queryByText("Couldn't load some cost sources.")).toBeNull());
    expect(form.getByRole("option", { name: "Workshop MK4" })).toBeInTheDocument();
  });

  it("keeps the draft after a concurrent estimate edit", async () => {
    const url = "/api/v1/files/2/production-cost";
    const base: ArtifactCostingRead = {
      ...anEditingBase(),
      currency: "USD",
      pricing_defaults: { margin_percent: 0, tax_percent: 0 },
      estimate: null,
      costs: null,
    };
    const app = renderApp(
      <ProductionCosting
        modelId={1}
        files={[aRevision({ id: 2 })]}
        initialFileId={2}
        jobs={[]}
        canEdit
        admin={false}
      />,
      {
        routes: {
          [`GET ${url}`]: json(base),
          [`PUT ${url}`]: json({ detail: "edit_conflict" }, 412),
          "GET /api/v1/filament-profiles": json([]),
          "GET /api/v1/printer-profiles": json([]),
          "GET /api/v1/pricing-templates": json([]),
        },
      },
    );

    const user = userEvent.setup();
    const form = within(await screen.findByRole("form", { name: "Production estimate" }));
    await user.click(form.getByRole("button", { name: "Edit inputs" }));
    await user.type(form.getByLabelText("Estimated time per print"), "30");
    await user.type(form.getByLabelText("Material name"), "PETG");
    await user.type(form.getByLabelText("Filament per print"), "10");
    await user.type(form.getByLabelText("Cost per kg (USD)"), "20");
    const save = form.getByRole("button", { name: "Save estimate" });
    await user.click(save);

    const review = await screen.findByRole("button", { name: "Review current estimate" });
    expect(form.getByLabelText("Material name")).toHaveValue("PETG");
    expect(save).toBeDisabled();

    app.route({ [`GET ${url}`]: json({ ...base, edit_version: base.edit_version + 1 }) });
    await user.click(review);
    expect(form.getByLabelText("Material name")).toHaveValue("PETG");
    await waitFor(() => expect(save).toBeEnabled());
  });

  describe("the file being estimated", () => {
    const first = aRevision({ id: 1, version: 1, original_filename: "clip-a.gcode" });
    const second = aRevision({ id: 2, version: 2, original_filename: "clip-b.gcode" });
    const receipt = (others: number[]): ArtifactCostingRead => ({
      ...anEditingBase(),
      currency: "USD",
      pricing_defaults: { margin_percent: 0, tax_percent: 0 },
      estimate: null,
      costs: null,
      other_estimate_file_ids: others,
    });
    const routes: RouteTable = {
      "GET /api/v1/files/1/production-cost": json(receipt([])),
      "GET /api/v1/files/2/production-cost": json(receipt([1])),
    };
    const costing = (opened: number) => (
      <ProductionCosting
        modelId={1}
        files={[first, second]}
        initialFileId={opened}
        jobs={[]}
        canEdit
        admin={false}
      />
    );
    function Page() {
      const [opened, setOpened] = useState(1);
      return (
        <>
          <button type="button" onClick={() => setOpened(2)}>
            Follow the link
          </button>
          {costing(opened)}
        </>
      );
    }

    it("follows a link to another revision", async () => {
      const user = userEvent.setup();
      renderApp(<Page />, { routes });
      expect(await screen.findByLabelText("File")).toHaveValue("1");
      await user.click(screen.getByRole("button", { name: "Follow the link" }));

      expect(screen.getByLabelText("File")).toHaveValue("2");
    });

    it("keeps the file the reader picks", async () => {
      const user = userEvent.setup();
      renderApp(costing(1), { routes });
      await user.selectOptions(await screen.findByLabelText("File"), "2");

      expect(screen.getByLabelText("File")).toHaveValue("2");
    });

    it("opens the estimate saved on another revision", async () => {
      const user = userEvent.setup();
      renderApp(costing(2), { routes });
      const notice = within(await screen.findByRole("group", { name: "Other saved estimates" }));
      await user.click(notice.getByRole("button", { name: "Rev 1 · clip-a.gcode" }));

      expect(screen.getByLabelText("File")).toHaveValue("1");
      expect(screen.queryByRole("group", { name: "Other saved estimates" })).toBeNull();
    });
  });

  it("separates the filament of a print from the filament of each piece", async () => {
    const user = userEvent.setup();
    renderApp(
      <ProductionCosting
        modelId={1}
        files={[
          aRevision({ metadata: aMetadata({ filament_weight_g: 100, estimated_time_s: 3600 }) }),
        ]}
        initialFileId={1}
        jobs={[]}
        canEdit
        admin={false}
      />,
      {
        routes: {
          "GET /api/v1/files/1/production-cost": json({
            ...anEditingBase(),
            currency: "USD",
            pricing_defaults: { margin_percent: 0, tax_percent: 0 },
            estimate: null,
            costs: null,
            slicer_filament_cost: 2,
          }),
        },
      },
    );
    await user.click(await screen.findByRole("button", { name: "Edit inputs" }));
    await user.clear(screen.getByLabelText("Pieces per print"));
    await user.type(screen.getByLabelText("Pieces per print"), "3");

    const print = within(screen.getByLabelText("Cost per print"));
    expect(print.getAllByRole("definition").map((cost) => cost.textContent)).toEqual([
      "$2.00",
      "$2.00",
    ]);
    const piece = within(screen.getByLabelText("Cost per piece"));
    expect(piece.getByText("Filament").closest("div")).toHaveTextContent("Filament$0.67100%");
  });

  describe("versioned budgets", () => {
    const url = "/api/v1/files/1/production-cost";
    const base = anEditingBase();
    const legacy = {
      pieces: 4,
      print_minutes: 30,
      materials: [{ name: "PLA", grams: 100, cost_per_kg: 20, spool_id: null }],
      printer: null,
      pricing: { margin_percent: 15, tax_percent: 0 },
      currency: "KWD",
    };
    const catalogLine = {
      kind: "unit",
      category: "packaging",
      label: "Piece sleeve",
      quantity: "2",
      unit: "sleeve",
      indivisible: true,
      unit_price: "1.123456",
    } as const;
    const frozenLine = {
      line: catalogLine,
      source: "catalog",
      scope: "piece",
      item_id: 17,
      version: 3,
      currency: "KWD",
      effective_at: "2026-03-01T10:00:00Z",
      actor_id: 1,
    } as const;
    const quote: ArtifactBudgetQuote = {
      ...base,
      preview_hash: "a".repeat(64),
      estimate: {
        ...legacy,
        budget_version: 2,
        budget: {
          commission_rate: "0.05",
          currency_exponent: 3,
          calculation_version: 1,
          lines: [frozenLine],
        },
      },
      costs: {
        material: 2,
        amortization: 0,
        maintenance: 0,
        electricity: 0,
        extra: 0,
        reprints: 0,
        production: 4,
        price_before_tax: 5,
        profit: 0.75,
        tax: 0,
        final_price: 5,
        budget: {
          repeatable: "2.000000",
          attempt_expenses: "0.000000",
          lot_expenses: "0.000000",
          piece_expenses: "8.987648",
          failure_provision: "1.000000",
          base_cost: "11.987648",
          cost_per_piece: "2.996912",
          price_before_tax: "14.984560",
          commission: "0.749228",
          margin: "2.247684",
          tax: "0.000000",
          final_price: "14.984560",
          line_amounts: ["8.987648"],
        },
      },
    };
    const versioned: ArtifactCostingRead = {
      ...base,
      currency: "USD",
      pricing_defaults: legacy.pricing,
      estimate: quote.estimate,
      costs: quote.costs,
    };
    const legacyReceipt = {
      ...versioned,
      estimate: legacy,
      costs: { ...quote.costs, budget: undefined },
    };
    const catalog = {
      id: 17,
      version: 3,
      archived_at: null,
      archived_by: null,
      revision: {
        id: 101,
        item_id: 17,
        version: 3,
        line: catalogLine,
        currency: "KWD",
        scopes: ["piece"],
        effective_from: "2026-03-01T00:00:00Z",
        created_at: "2026-02-01T00:00:00Z",
        currency_exponent: 3,
        actor_id: 1,
      },
    };
    function renderBudget({
      receipt = legacyReceipt,
      routes = {},
      admin = false,
    }: {
      receipt?: ArtifactCostingRead;
      routes?: RouteTable;
      admin?: boolean;
    } = {}) {
      return renderApp(
        <ProductionCosting
          modelId={1}
          files={[aRevision()]}
          initialFileId={1}
          jobs={[]}
          canEdit
          admin={admin}
        />,
        {
          routes: {
            [`GET ${url}`]: json(receipt),
            "GET /api/v1/filament-profiles": json([]),
            "GET /api/v1/printer-profiles": json([]),
            ...routes,
          },
        },
      );
    }

    it("saves the reviewed server quote", async () => {
      const etags: (string | null)[] = [];
      const app = renderBudget({
        admin: true,
        routes: {
          "GET /api/v1/expense-items": json({ items: [catalog], next_cursor: null }),
          [`POST ${url}/preview`]: json(quote),
          [`PUT ${url}`]: (_path, init) => {
            etags.push(new Headers(init?.headers).get("If-Match"));
            return json({ ...versioned, edit_version: base.edit_version + 1 });
          },
        },
      });
      const user = userEvent.setup();
      await user.click(await screen.findByRole("button", { name: "Expanded budget" }));
      await user.selectOptions(screen.getByLabelText("Expense scope"), "piece");
      await user.click(screen.getByRole("button", { name: "Choose an expense template" }));
      await user.selectOptions(await screen.findByRole("combobox", { name: "Template" }), "101");
      await user.click(screen.getByRole("button", { name: "Apply template" }));
      const commission = screen.getByLabelText("Sales commission (0–1)");
      fireEvent.change(commission, { target: { value: "0,05" } });
      const save = screen.getByRole("button", { name: "Save estimate" });
      expect(save).toBeDisabled();
      await user.click(screen.getByRole("button", { name: "Preview budget" }));
      // The line shows the currency's precision and keeps the stored decimal in its title.
      expect(await screen.findByTitle("KWD 8.987648")).toHaveTextContent("KWD 8.988");
      expect(screen.getAllByTitle("KWD 14.98456")).toHaveLength(2);
      expect(screen.getAllByText("Failure provision")).toHaveLength(1);
      const request = JSON.parse(app.requestsWithMethod("POST")[0].body);
      expect(request.budget).toEqual({
        commission_rate: "0.05",
        lines: [{ source: "catalog", scope: "piece", item_id: 17, version: 3 }],
      });
      expect(app.requestsWithMethod("PUT")).toHaveLength(0);
      await user.click(save);
      expect(JSON.parse(app.requestsWithMethod("PUT")[0].body)).toEqual({
        ...request,
        preview_hash: quote.preview_hash,
      });
      expect(etags).toEqual([`"model-1-e${base.edit_epoch}-v${base.edit_version}"`]);
    });

    it("requires a new quote after a conflicting save", async () => {
      const app = renderBudget({
        routes: {
          [`POST ${url}/preview`]: json({
            ...quote,
            estimate: { ...quote.estimate, budget: { ...quote.estimate.budget, lines: [] } },
          }),
          [`PUT ${url}`]: json({ detail: "artifact_budget_preview_changed" }, 412),
        },
      });
      fireEvent.click(await screen.findByRole("button", { name: "Expanded budget" }));
      const commission = screen.getByLabelText("Sales commission (0–1)");
      fireEvent.change(commission, { target: { value: "0.05" } });
      const save = screen.getByRole("button", { name: "Save estimate" });
      const preview = screen.getByRole("button", { name: "Preview budget" });
      fireEvent.click(preview);
      await waitFor(() => expect(save).toBeEnabled());
      fireEvent.click(save);
      fireEvent.click(await screen.findByRole("button", { name: "Review current estimate" }));
      await waitFor(() => expect(preview).toBeEnabled());
      expect(commission).toHaveValue("0.05");
      expect(save).toBeDisabled();
      fireEvent.click(preview);
      await waitFor(() => expect(save).toBeEnabled());
      expect(app.requestsWithMethod("POST")).toHaveLength(2);
    });

    it("moves to the budget it previewed", async () => {
      const shown: Parameters<Element["scrollIntoView"]>[] = [];
      const scroll = Element.prototype.scrollIntoView;
      Element.prototype.scrollIntoView = (...options) => {
        shown.push(options);
      };
      onTestFinished(() => {
        Element.prototype.scrollIntoView = scroll;
      });
      renderBudget({ receipt: versioned, routes: { [`POST ${url}/preview`]: json(quote) } });
      const user = userEvent.setup();
      await user.click(await screen.findByRole("button", { name: "Preview budget" }));

      const preview = await screen.findByRole("group", { name: "Production cost preview" });
      expect(preview).toHaveFocus();
      expect(shown).toEqual([[{ block: "start" }]]);
    });

    it("invalidates the quote when a pricing input changes", async () => {
      renderBudget({ receipt: versioned, routes: { [`POST ${url}/preview`]: json(quote) } });
      const user = userEvent.setup();
      await user.click(await screen.findByRole("button", { name: "Preview budget" }));
      const save = screen.getByRole("button", { name: "Save estimate" });
      await waitFor(() => expect(save).toBeEnabled());
      await user.type(screen.getByLabelText("Sales commission (0–1)"), "1");
      expect(save).toBeDisabled();
    });

    it("reopens a frozen selection for a non-admin editor", async () => {
      const app = renderBudget({
        receipt: versioned,
        routes: { [`POST ${url}/preview`]: json(quote) },
      });
      const user = userEvent.setup();
      await user.selectOptions(await screen.findByLabelText("Expense scope"), "piece");
      expect(screen.getByDisplayValue("2")).toBeVisible();
      expect(screen.getByText("KWD 1.123456 / sleeve")).toBeVisible();
      expect(screen.queryByRole("button", { name: "Choose an expense template" })).toBeNull();
      await user.click(screen.getByRole("button", { name: "Preview budget" }));
      const request = JSON.parse(app.requestsWithMethod("POST")[0].body);
      expect(request.budget.lines).toEqual([
        {
          source: "catalog",
          scope: "piece",
          item_id: 17,
          version: 3,
          usage: { kind: "unit", quantity: "2" },
        },
      ]);
      expect(
        app.requestsWithMethod("GET").filter(({ url: path }) => path.includes("/expense-items")),
      ).toHaveLength(0);
    });

    it("clears a versioned estimate explicitly", async () => {
      const app = renderBudget({
        receipt: versioned,
        routes: {
          [`PUT ${url}`]: json({
            ...versioned,
            estimate: null,
            costs: null,
            edit_version: base.edit_version + 1,
          }),
        },
      });
      const user = userEvent.setup();
      await user.click(await screen.findByRole("button", { name: "Clear estimate" }));
      const dialog = within(
        await screen.findByRole("dialog", { name: "Clear production estimate?" }),
      );
      await user.click(dialog.getByRole("button", { name: "Clear estimate" }));
      expect(JSON.parse(app.requestsWithMethod("PUT")[0].body)).toEqual({
        budget_version: 2,
        estimate: null,
      });
    });
  });
});
