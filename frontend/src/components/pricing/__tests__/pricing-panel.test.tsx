/*
 * How a cost becomes a price, for the whole Vault.
 *
 * The default is the pair of rates new estimates start from, stored in the vault
 * configuration; templates are separate documents. Making a template the default
 * therefore copies its rates and nothing else, and a template is the default while it
 * holds those rates. Margin is a share of the price before tax, so a cost of 6.00 at
 * 40% sells for 10.00 and never for 8.40.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { PricingPanel } from "@/components/pricing/pricing-panel";
import { aVaultConfig } from "@/test-support/factories";
import { json, memberSession, renderApp, type RouteTable } from "@/test-support/render";
import type { PricingTemplate } from "@/types/production-costing";

const TEMPLATES = "/api/v1/pricing-templates";
const CONFIG = aVaultConfig({
  currency: "EUR",
  pricing_defaults: { margin_percent: 0, tax_percent: 0 },
});

function aTemplate(over: Partial<PricingTemplate> = {}): PricingTemplate {
  return { id: "workshop", name: "Workshop", margin_percent: 40, tax_percent: 10, ...over };
}

function renderPanel(rows: PricingTemplate[], routes: RouteTable = {}, admin = true) {
  return renderApp(<PricingPanel admin={admin} />, {
    auth: admin ? undefined : memberSession(),
    routes: {
      [`GET ${TEMPLATES}`]: () => json(rows),
      "GET /api/v1/config": json(CONFIG),
      ...routes,
    },
  });
}

const row = (name: string) => screen.findByRole("row", { name });

async function chooseFromMenu(name: string, action: string) {
  await userEvent.click(await screen.findByRole("button", { name: `More actions for ${name}` }));
  await userEvent.click(await screen.findByRole("menuitem", { name: action }));
}

async function describeTemplate(name: string, margin: string, tax: string) {
  await userEvent.click(await screen.findByRole("button", { name: "New template" }));
  const dialog = within(await screen.findByRole("dialog", { name: "New pricing template" }));
  await userEvent.type(dialog.getByLabelText("Name"), name);
  await userEvent.type(dialog.getByLabelText("Profit margin (%)"), margin);
  await userEvent.clear(dialog.getByLabelText("Tax (%)"));
  await userEvent.type(dialog.getByLabelText("Tax (%)"), tax);
  return dialog;
}

describe("PricingPanel", () => {
  describe("what a price is made of", () => {
    it("prices the example cost with each template", async () => {
      renderPanel([aTemplate()]);

      const cells = within(await row("Workshop"))
        .getAllByRole("cell")
        .map((cell) => cell.textContent);

      expect(cells.slice(1, 5)).toEqual(["40%", "10%", "10.00", "11.00"]);
    });

    it("prices another example cost", async () => {
      renderPanel([aTemplate()]);
      const example = await screen.findByLabelText("Example cost");
      await row("Workshop");

      await userEvent.clear(example);
      await userEvent.type(example, "12");

      expect(within(await row("Workshop")).getByRole("cell", { name: "22.00" })).toBeVisible();
    });

    it("shows no price for a cost that is not a number", async () => {
      renderPanel([aTemplate()]);
      const example = await screen.findByLabelText("Example cost");
      await userEvent.clear(example);
      await userEvent.type(example, "abc");

      expect(example).toBeInvalid();
      expect(within(await row("Workshop")).queryByText("11.00")).toBeNull();
    });
  });

  describe("the default", () => {
    it("lists the current rates when no template holds them", async () => {
      renderPanel([aTemplate()]);

      const cost = (await screen.findByText("At cost, no tax")).closest("[role=row]");

      expect(cost).toHaveTextContent("Default");
      expect(cost).toHaveTextContent("Used until you make a template the default.");
    });

    it("marks the template that holds the default rates", async () => {
      renderPanel([aTemplate()], {
        "GET /api/v1/config": json(
          aVaultConfig({ pricing_defaults: { margin_percent: 40, tax_percent: 10 } }),
        ),
      });

      expect(await within(await row("Workshop")).findByText("Default")).toBeVisible();
      expect(screen.queryByText("At cost, no tax")).toBeNull();
    });

    it("copies the rates of the chosen template", async () => {
      const app = renderPanel([aTemplate()], {
        "PUT /api/v1/config": json({
          ...CONFIG,
          edit_version: 2,
          pricing_defaults: { margin_percent: 40, tax_percent: 10 },
        }),
      });
      const choose = await screen.findByRole("button", { name: "Make Workshop the default" });
      await waitFor(() => expect(choose).toBeEnabled());

      await userEvent.click(choose);

      expect(await within(await row("Workshop")).findByText("Default")).toBeVisible();
      expect(app.requestsWithMethod("PUT").map(({ body }) => JSON.parse(body))).toEqual([
        { pricing_defaults: { margin_percent: 40, tax_percent: 10 } },
      ]);
    });

    it("asks for a review when somebody else changed the settings", async () => {
      renderPanel([aTemplate()], {
        "PUT /api/v1/config": json({ detail: "edit_conflict" }, 412),
      });
      const choose = await screen.findByRole("button", { name: "Make Workshop the default" });
      await waitFor(() => expect(choose).toBeEnabled());

      await userEvent.click(choose);

      expect(await screen.findByRole("button", { name: "Review latest version" })).toBeVisible();
      expect(choose).toBeDisabled();
    });
  });

  describe("a new template", () => {
    it("shows the price while the rates are typed", async () => {
      renderPanel([]);

      const dialog = await describeTemplate("Workshop", "40", "10");

      expect(dialog.getByText(/^sells for/)).toHaveTextContent("11.00");
      expect(dialog.getByLabelText("Profit margin (%)")).toHaveAccessibleDescription(
        "Share of the price, not of the cost.",
      );
    });

    it("joins the list after saving", async () => {
      const rows: PricingTemplate[] = [];
      const app = renderPanel(rows, {
        [`POST ${TEMPLATES}`]: () => {
          rows.push(aTemplate());
          return json(aTemplate(), 201);
        },
      });
      const dialog = await describeTemplate(" Workshop ", "40", "10");

      await userEvent.click(dialog.getByRole("button", { name: "Save template" }));

      expect(await row("Workshop")).toBeVisible();
      expect(app.requestsWithMethod("POST").map(({ body }) => JSON.parse(body))).toEqual([
        { name: "Workshop", margin_percent: 40, tax_percent: 10 },
      ]);
      expect(app.requestsWithMethod("PUT")).toHaveLength(0);
    });

    it("becomes the default when asked", async () => {
      const app = renderPanel([], {
        [`POST ${TEMPLATES}`]: json(aTemplate(), 201),
        "PUT /api/v1/config": json({ ...CONFIG, edit_version: 2 }),
      });
      const dialog = await describeTemplate("Workshop", "40", "10");
      await userEvent.click(dialog.getByRole("switch", { name: "Use for new estimates" }));

      await userEvent.click(dialog.getByRole("button", { name: "Save template" }));

      await waitFor(() => expect(app.requestsWithMethod("PUT")).toHaveLength(1));
      expect(JSON.parse(app.requestsWithMethod("PUT")[0].body)).toEqual({
        pricing_defaults: { margin_percent: 40, tax_percent: 10 },
      });
    });

    it.each([
      { problem: "a margin of 100%", margin: "100", tax: "0" },
      { problem: "a negative margin", margin: "-1", tax: "0" },
      { problem: "a tax above 100%", margin: "10", tax: "101" },
    ])("refuses $problem", async ({ margin, tax }) => {
      const app = renderPanel([]);
      const dialog = await describeTemplate("Workshop", margin, tax);

      await userEvent.click(dialog.getByRole("button", { name: "Save template" }));

      expect(screen.getByRole("dialog", { name: "New pricing template" })).toBeVisible();
      expect(app.requestsWithMethod("POST")).toHaveLength(0);
    });

    it("keeps what was typed when the server refuses it", async () => {
      renderPanel([], {
        [`POST ${TEMPLATES}`]: json({ detail: "Command unavailable" }, 503),
      });
      const dialog = await describeTemplate("Workshop", "40", "10");

      await userEvent.click(dialog.getByRole("button", { name: "Save template" }));

      expect(
        await screen.findByText("The server had a problem. Try again in a moment."),
      ).toBeVisible();
      expect(dialog.getByLabelText("Name")).toHaveValue("Workshop");
    });
  });

  describe("a saved template", () => {
    it("changes under the same name", async () => {
      const rows = [aTemplate()];
      const app = renderPanel(rows, {
        [`PUT ${TEMPLATES}/workshop`]: () => {
          rows[0] = aTemplate({ margin_percent: 25 });
          return json(rows[0]);
        },
      });
      await chooseFromMenu("Workshop", "Edit");
      const dialog = within(await screen.findByRole("dialog", { name: "Edit pricing template" }));
      await userEvent.clear(dialog.getByLabelText("Profit margin (%)"));
      await userEvent.type(dialog.getByLabelText("Profit margin (%)"), "25");

      await userEvent.click(dialog.getByRole("button", { name: "Save template" }));

      await waitFor(async () => expect(await row("Workshop")).toHaveTextContent("25%"));
      expect(JSON.parse(app.requestsWithMethod("PUT")[0].body)).toMatchObject({
        name: "Workshop",
        margin_percent: 25,
        tax_percent: 10,
      });
    });

    it("stays when the deletion is cancelled", async () => {
      const app = renderPanel([aTemplate()]);
      await chooseFromMenu("Workshop", "Delete");
      const confirmation = within(
        await screen.findByRole("dialog", { name: "Delete pricing template?" }),
      );

      await userEvent.click(confirmation.getByRole("button", { name: "Cancel" }));

      expect(await row("Workshop")).toBeVisible();
      expect(app.requestsWithMethod("DELETE")).toHaveLength(0);
    });

    it("leaves the list after a confirmed deletion", async () => {
      const rows = [aTemplate()];
      renderPanel(rows, {
        [`DELETE ${TEMPLATES}/workshop`]: () => {
          rows.pop();
          return json(null, 204);
        },
      });
      await chooseFromMenu("Workshop", "Delete");
      const confirmation = within(
        await screen.findByRole("dialog", { name: "Delete pricing template?" }),
      );

      await userEvent.click(confirmation.getByRole("button", { name: "Delete template" }));

      await waitFor(() => expect(screen.queryByRole("row", { name: "Workshop" })).toBeNull());
    });
  });

  describe("for a member", () => {
    it("shows the rates without the ways to change them", async () => {
      const app = renderPanel([aTemplate()], {}, false);

      expect(await row("Workshop")).toHaveTextContent("40%");
      expect(screen.queryByRole("button", { name: "New template" })).toBeNull();
      expect(screen.queryByRole("button", { name: "Make Workshop the default" })).toBeNull();
      expect(screen.queryByRole("button", { name: "More actions for Workshop" })).toBeNull();
      expect(app.requests().some(({ url }) => url === "/api/v1/config")).toBe(false);
    });
  });

  it("recovers from templates that could not be read", async () => {
    let reads = 0;
    renderPanel([], {
      [`GET ${TEMPLATES}`]: () =>
        ++reads === 1 ? json({ detail: "Not reachable" }, 503) : json([aTemplate()]),
    });
    await screen.findByText("Could not load pricing templates.");

    await userEvent.click(screen.getByRole("button", { name: "Retry" }));

    expect(await row("Workshop")).toBeVisible();
  });
});
