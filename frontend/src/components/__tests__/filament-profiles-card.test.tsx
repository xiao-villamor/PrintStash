/*
 * The filament and printer presets: the numbers every print cost is computed
 * from.
 *
 * These rows save on blur rather than on a button, which is what makes them
 * quick to edit and also what makes them easy to get wrong. A row that saves the
 * value it started with, or saves on every keystroke, is invisible either way —
 * the user sees the field they typed in and no error. So the tests assert the
 * request each edit produces, and that leaving a row unchanged produces none.
 *
 * Cost per kg is the one field with consequences beyond this card: it multiplies
 * into every print's price, so an empty box has to mean "unknown" rather than
 * zero. A preset silently costed at zero makes a whole library's statistics
 * wrong in a direction nobody questions.
 *
 * Spoolman is the other axis. When it is the source of truth its presets are
 * read-only here, because a local edit would be overwritten on the next sync and
 * the user would have no way to tell why their change reverted.
 */

import "@testing-library/jest-dom/vitest";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { FilamentProfilesCard } from "@/components/filament-profiles-card";
import { PricingTemplatesPanel } from "@/components/pricing-templates";
import { anEditingBase, aPrinter, aVaultConfig } from "@/test-support/factories";
import { clearLogin } from "@/lib/auth-store";
import { queryClient, queryKeys } from "@/lib/query-client";
import { json, memberSession, renderApp, type RenderAppOptions } from "@/test-support/render";
import type { FilamentProfileRead, PrinterProfileRead } from "@/types";

const FROZEN_NOW = "2026-01-01T00:00:00Z";

describe("Pricing templates in Profiles", () => {
  it("lists pricing templates without management actions for non-admins", async () => {
    renderApp(<PricingTemplatesPanel admin={false} />, {
      routes: {
        "GET /api/v1/pricing-templates": json([
          { id: "standard", name: "Standard rates", margin_percent: 20, tax_percent: 10 },
        ]),
      },
    });

    expect(await screen.findByText("Standard rates")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Save pricing template" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Delete Standard rates" })).toBeNull();
  });
});

function aFilamentProfile(over: Partial<FilamentProfileRead> = {}): FilamentProfileRead {
  return {
    ...anEditingBase(),
    id: 1,
    name: "Everyday PLA",
    material_type: "PLA",
    material_brand: "Prusament",
    cost_per_kg: 24.5,
    notes: null,
    usage_count: 0,
    spoolman_filament_id: null,
    density_g_cm3: null,
    diameter_mm: null,
    created_at: FROZEN_NOW,
    updated_at: FROZEN_NOW,
    ...over,
  };
}

function aPrinterProfile(over: Partial<PrinterProfileRead> = {}): PrinterProfileRead {
  return {
    ...anEditingBase(),
    id: 1,
    name: "Voron 2.4 — 0.4 mm",
    printer_model: "Voron 2.4",
    slicer_name: null,
    nozzle_diameter_mm: 0.4,
    expenses: null,
    notes: null,
    usage_count: 0,
    created_at: FROZEN_NOW,
    updated_at: FROZEN_NOW,
    ...over,
  };
}

async function openProfileRows() {
  await waitFor(() => expect(queryClient.isFetching()).toBe(0));
  for (const button of screen.queryAllByRole("button", { name: /^View details for / })) {
    await userEvent.click(button);
  }
  for (const button of screen.queryAllByRole("button", { name: /^Edit preset / })) {
    await userEvent.click(button);
  }
  const heading =
    screen.queryByRole("heading", { name: "Filament presets" }) ??
    screen.queryByRole("heading", { name: "Printer presets" });
  if (heading) await userEvent.click(heading);
}

async function renderCard(
  options: RenderAppOptions & {
    filaments?: FilamentProfileRead[];
    printers?: PrinterProfileRead[];
    spoolman?: boolean;
    expand?: boolean;
  } = {},
) {
  const {
    filaments = [aFilamentProfile()],
    printers = [aPrinterProfile()],
    spoolman = false,
    expand = true,
    seed = [],
    routes = {},
    ...rest
  } = options;
  const result = renderApp(<FilamentProfilesCard />, {
    seed: [
      [queryKeys.spoolmanStatus, { enabled: spoolman, url: null, reachable: spoolman }],
      ...seed,
    ],
    routes: {
      "GET /api/v1/filament-profiles": json(filaments),
      "GET /api/v1/printer-profiles": json(printers),
      "GET /api/v1/spoolman/status": json({ enabled: spoolman, url: null, reachable: spoolman }),
      "GET /api/v1/slicer-profiles": json({ items: [], next_before_id: null }),
      "GET /api/v1/fleet/summary": json({ printers: [] }),
      ...routes,
    },
    ...rest,
  });
  if (expand) await openProfileRows();
  return result;
}

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("FilamentProfilesCard", () => {
  describe("printer links", () => {
    it("links to settings for printers using the selected cost profile", async () => {
      await renderCard({
        at: "/profiles?tab=printers",
        expand: false,
        routes: {
          "GET /api/v1/printers": json([
            aPrinter({ id: 6, name: "Bench printer", cost_profile_id: 1 }),
            aPrinter({ id: 7, name: "Spare printer", cost_profile_id: null }),
          ]),
        },
      });
      const section = within(await screen.findByRole("region", { name: "Assigned printers" }));
      expect(section.getByRole("link", { name: "Bench printer" })).toHaveAttribute(
        "href",
        "/printers/6?tab=settings",
      );
      expect(section.queryByRole("link", { name: "Spare printer" })).not.toBeInTheDocument();
    });

    it.each([
      { kind: "local", profile: aFilamentProfile(), matchingId: 6, slot: "AMS 1" },
      {
        kind: "synced",
        profile: aFilamentProfile({ spoolman_filament_id: 11 }),
        matchingId: 7,
        slot: "AMS 2",
      },
    ])(
      "links to the loaded slot for a $kind filament preset",
      async ({ profile, matchingId, slot }) => {
        await renderCard({
          filaments: [profile],
          expand: false,
          routes: {
            "GET /api/v1/fleet/summary": json({
              printers: [
                {
                  printer_id: 6,
                  name: "Bench printer",
                  loaded_material_slots: [
                    {
                      label: "AMS 1",
                      material_type: "pla",
                      material_brand: "Prusament",
                      spool_filament_id: 8,
                    },
                  ],
                },
                {
                  printer_id: 7,
                  name: "Spare printer",
                  loaded_material_slots: [
                    {
                      label: "AMS 2",
                      material_type: "PLA",
                      material_brand: "Generic",
                      spool_filament_id: 11,
                    },
                  ],
                },
              ],
            }),
          },
        });
        const section = within(
          await screen.findByRole("region", { name: "Printers with matching filament" }),
        );
        expect(section.getByRole("link", { name: new RegExp(slot) })).toHaveAttribute(
          "href",
          `/printers/${matchingId}?tab=materials`,
        );
        expect(section.getAllByRole("link")).toHaveLength(1);
      },
    );
  });

  describe("listing presets", () => {
    it.each(["filament", "printer"] as const)("hides a denied %s catalog", async (kind) => {
      const app = await renderCard();
      if (kind === "printer") await userEvent.click(screen.getByRole("tab", { name: /Printers/ }));
      await openProfileRows();
      const label = kind === "filament" ? "Filament preset name 1" : "Printer preset name 1";
      await screen.findByLabelText(label);
      const path =
        kind === "filament" ? "GET /api/v1/filament-profiles" : "GET /api/v1/printer-profiles";
      const queryKey = kind === "filament" ? queryKeys.filamentProfiles : queryKeys.printerProfiles;
      app.route({ [path]: json({ detail: "permission_denied" }, 403) });

      await act(async () => {
        await app.client.invalidateQueries({ queryKey });
      });

      await screen.findByRole("alert");
      expect(screen.queryByLabelText(label)).not.toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Retry" })).toBeEnabled();
      app.route({ [path]: json(kind === "filament" ? [aFilamentProfile()] : [aPrinterProfile()]) });
      await userEvent.click(screen.getByRole("button", { name: "Retry" }));
      await openProfileRows();
      expect(await screen.findByLabelText(label)).toBeVisible();
    });

    it("lists the filament presets", async () => {
      await renderCard();

      expect(await screen.findByLabelText("Filament preset name 1")).toHaveValue("Everyday PLA");
    });

    it("preserves a filament draft during a catalog refresh", async () => {
      const user = userEvent.setup();
      const app = await renderCard();
      const name = await screen.findByRole("textbox", { name: "Filament preset name 1" });
      await user.clear(name);
      await user.type(name, "Local draft");
      app.route({
        "GET /api/v1/filament-profiles": json([aFilamentProfile({ name: "Remote rename" })]),
      });

      await act(async () => {
        await app.client.invalidateQueries({ queryKey: queryKeys.filamentProfiles });
      });

      expect(
        app.requestsWithMethod("GET").filter((call) => call.url.endsWith("/filament-profiles")),
      ).toHaveLength(2);
      expect(name).toHaveValue("Local draft");
    });

    it("keeps another row draft after creating a preset", async () => {
      const user = userEvent.setup();
      const app = await renderCard({
        routes: {
          "POST /api/v1/filament-profiles": json(
            aFilamentProfile({ id: 2, name: "Second preset" }),
          ),
        },
      });
      fireEvent.change(await screen.findByRole("textbox", { name: "Filament preset name 1" }), {
        target: { value: "Local draft" },
      });
      await user.click(screen.getByRole("button", { name: "New filament preset" }));
      await user.type(
        within(screen.getByRole("form", { name: "Create filament preset" })).getByRole("textbox", {
          name: "Name",
        }),
        "Second preset",
      );

      await user.click(screen.getByRole("button", { name: "Add preset" }));

      await waitFor(() =>
        expect(
          app.requestsWithMethod("GET").filter((call) => call.url.endsWith("/filament-profiles")),
        ).toHaveLength(2),
      );
      expect(app.requestsWithMethod("POST")).toHaveLength(1);
      expect(screen.getByRole("textbox", { name: "Filament preset name 1" })).toHaveValue(
        "Local draft",
      );
    });

    it("recovers a failed catalog read without rendering empty success", async () => {
      const user = userEvent.setup();
      const app = await renderCard({
        routes: { "GET /api/v1/filament-profiles": json({ detail: "offline" }, 500) },
      });
      await screen.findByRole("alert");
      expect(screen.queryByText("No filament presets")).toBeNull();
      app.route({ "GET /api/v1/filament-profiles": json([aFilamentProfile()]) });

      await user.click(screen.getByRole("button", { name: "Retry" }));
      await openProfileRows();

      expect(await screen.findByRole("textbox", { name: "Filament preset name 1" })).toHaveValue(
        "Everyday PLA",
      );
    });

    it("preserves a printer draft during a catalog refresh", async () => {
      const user = userEvent.setup();
      const app = await renderCard();
      await user.click(screen.getByRole("tab", { name: /Printers/ }));
      await openProfileRows();
      const name = await screen.findByRole("textbox", { name: "Printer preset name 1" });
      await user.clear(name);
      await user.type(name, "Local printer draft");
      app.route({
        "GET /api/v1/printer-profiles": json([aPrinterProfile({ name: "Remote printer" })]),
      });

      await act(async () => {
        await app.client.invalidateQueries({ queryKey: queryKeys.printerProfiles });
      });

      expect(
        app.requestsWithMethod("GET").filter((call) => call.url.endsWith("/printer-profiles")),
      ).toHaveLength(2);
      expect(name).toHaveValue("Local printer draft");
    });

    it("opens on the filament tab", async () => {
      await renderCard();

      expect(await screen.findByText("Filament presets")).toBeInTheDocument();
    });

    it("shows the printer presets on their own tab", async () => {
      const user = userEvent.setup();
      await renderCard();
      await screen.findByText("Filament presets");

      await user.click(screen.getByRole("tab", { name: /Printers/ }));

      await openProfileRows();

      expect(await screen.findByText("Printer presets")).toBeInTheDocument();
    });

    it("says so when the presets could not be loaded", async () => {
      await renderCard({
        routes: { "GET /api/v1/filament-profiles": json({ detail: "unavailable" }, 503) },
      });

      expect(await screen.findByRole("alert")).toBeInTheDocument();
    });
  });

  describe("new preset drafts", () => {
    it.each(["filament", "printer"] as const)("discards a canceled new %s preset", async (kind) => {
      const user = userEvent.setup();
      const app = await renderCard();
      if (kind === "printer") await user.click(screen.getByRole("tab", { name: /Printers/ }));
      await openProfileRows();
      const existingName = await screen.findByRole("textbox", {
        name: kind === "filament" ? "Filament preset name 1" : "Printer preset name 1",
      });
      fireEvent.change(existingName, { target: { value: "Unsaved existing row" } });
      const opener = screen.getByRole("button", {
        name: kind === "filament" ? "New filament preset" : "New printer preset",
      });
      await user.click(opener);
      const formName = kind === "filament" ? "Create filament preset" : "Create printer preset";
      const form = screen.getByRole("form", { name: formName });
      for (const field of within(form).getAllByRole("textbox")) await user.type(field, "12");

      await user.click(screen.getByRole("button", { name: "Cancel" }));

      await waitFor(() =>
        expect(screen.queryByRole("form", { name: formName })).not.toBeInTheDocument(),
      );
      expect(opener).toHaveFocus();
      await user.click(opener);
      for (const field of within(screen.getByRole("form", { name: formName })).getAllByRole(
        "textbox",
      )) {
        expect(field).toHaveValue("");
      }
      expect(existingName).toHaveValue("Unsaved existing row");
      expect(app.requestsWithMethod("POST")).toHaveLength(0);
      expect(app.requestsWithMethod("PATCH")).toHaveLength(0);
    });

    it.each(["filament", "printer"] as const)(
      "preserves a collapsed new %s preset",
      async (kind) => {
        const user = userEvent.setup();
        await renderCard();
        if (kind === "printer") await user.click(screen.getByRole("tab", { name: /Printers/ }));
        await openProfileRows();
        const opener = screen.getByRole("button", {
          name: kind === "filament" ? "New filament preset" : "New printer preset",
        });
        await user.click(opener);
        const formName = kind === "filament" ? "Create filament preset" : "Create printer preset";
        await user.type(
          within(screen.getByRole("form", { name: formName })).getByRole("textbox", {
            name: "Name",
          }),
          "Draft to resume",
        );

        const dialogName = kind === "filament" ? "New filament preset" : "New printer preset";
        await user.click(
          within(screen.getByRole("dialog", { name: dialogName })).getByRole("button", {
            name: "Close",
          }),
        );
        await waitFor(() =>
          expect(screen.queryByRole("dialog", { name: dialogName })).not.toBeInTheDocument(),
        );
        await user.click(opener);

        expect(
          within(screen.getByRole("form", { name: formName })).getByRole("textbox", {
            name: "Name",
          }),
        ).toHaveValue("Draft to resume");
      },
    );
  });

  describe("creating a filament preset", () => {
    it("labels preset cost with the configured currency", async () => {
      const config = aVaultConfig({ currency: "EUR" });
      await renderCard({
        expand: false,
        seed: [[queryKeys.vaultConfig, config]],
        routes: { "GET /api/v1/config": json(config) },
      });
      await userEvent.click(screen.getByRole("button", { name: "New filament preset" }));
      expect(await screen.findByLabelText("Cost per kg (EUR)")).toHaveAccessibleDescription(
        "Euro per kilogram. Enter zero or a positive amount.",
      );
    });

    it("does not expose cached administrator currency to a member", async () => {
      const app = await renderCard({
        expand: false,
        auth: memberSession(),
        seed: [[queryKeys.vaultConfig, aVaultConfig({ currency: "EUR" })]],
      });
      await userEvent.click(screen.getByRole("button", { name: "New filament preset" }));
      const dialog = screen.getByRole("dialog", { name: "New filament preset" });
      expect(within(dialog).getByLabelText("Cost per kg")).toHaveAccessibleDescription(
        "Enter zero or a positive amount.",
      );
      expect(
        app.requestsWithMethod("GET").filter((request) => request.url.endsWith("/api/v1/config")),
      ).toHaveLength(0);
    });
    async function openForm(user: ReturnType<typeof userEvent.setup>) {
      await screen.findByText("Filament presets");
      await user.click(screen.getByRole("button", { name: /New filament/ }));
    }

    it("refuses a preset with no name", async () => {
      const user = userEvent.setup();
      await renderCard();

      await openForm(user);

      await user.click(screen.getByRole("button", { name: "Add preset" }));

      expect(await screen.findByText("Name is required.")).toBeVisible();
    });

    it("explains an invalid filament cost beside the field", async () => {
      const user = userEvent.setup();
      await renderCard();
      await openForm(user);
      await user.type(screen.getByPlaceholderText("Everyday PLA"), "PETG");
      await user.type(screen.getAllByLabelText(/Cost per kg/)[0]!, "12x");

      await user.click(screen.getByRole("button", { name: "Add preset" }));

      expect(await screen.findByText("Invalid filament cost")).toBeVisible();
    });

    it("POSTs the preset the user described", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = await renderCard({
        routes: {
          "POST /api/v1/filament-profiles": json(aFilamentProfile({ id: 2, name: "PETG" })),
        },
      });
      await openForm(user);
      await user.type(screen.getByPlaceholderText("Everyday PLA"), "PETG");
      await user.type(screen.getByPlaceholderText("PLA, PETG…"), "PETG");

      await user.click(screen.getByRole("button", { name: "Add preset" }));

      await waitFor(() =>
        expect(
          JSON.parse(
            requestsWithMethod("POST").find((call) => call.url.includes("filament-profiles"))
              ?.body ?? "{}",
          ),
        ).toMatchObject({ name: "PETG", material_type: "PETG" }),
      );
    });

    it.each(["19,95", "19.95"])("creates a filament preset with cost %s", async (input) => {
      const user = userEvent.setup();
      const app = await renderCard({
        expand: false,
        routes: {
          "POST /api/v1/filament-profiles": json(aFilamentProfile({ id: 2, cost_per_kg: 19.95 })),
        },
      });
      await openForm(user);
      const dialog = within(screen.getByRole("dialog", { name: "New filament preset" }));
      await user.type(dialog.getByRole("textbox", { name: "Name" }), "PETG");
      await user.type(dialog.getByRole("textbox", { name: /Cost per kg/ }), input);
      await user.click(dialog.getByRole("button", { name: "Add preset" }));

      await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
      expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toMatchObject({
        cost_per_kg: 19.95,
      });
    });

    it("sends no cost when the field is left empty", async () => {
      // An empty box means "unknown", not zero. A preset silently costed at zero
      // makes every print using it look free.
      const user = userEvent.setup();
      const { requestsWithMethod } = await renderCard({
        routes: {
          "POST /api/v1/filament-profiles": json(aFilamentProfile({ id: 2, name: "PETG" })),
        },
      });
      await openForm(user);
      await user.type(screen.getByPlaceholderText("Everyday PLA"), "PETG");

      await user.click(screen.getByRole("button", { name: "Add preset" }));

      await waitFor(() =>
        expect(
          JSON.parse(
            requestsWithMethod("POST").find((call) => call.url.includes("filament-profiles"))
              ?.body ?? "{}",
          ),
        ).toMatchObject({ cost_per_kg: null }),
      );
    });
  });

  describe("editing a preset in place", () => {
    it.each(["filament", "printer"] as const)(
      "sends the original %s base after background refresh",
      async (kind) => {
        const user = userEvent.setup();
        let headers = new Headers();
        const app = await renderCard({
          routes: {
            [`PATCH /api/v1/${kind}-profiles/1`]: (_url, init) => {
              headers = new Headers(init?.headers);
              return json({ detail: "edit_conflict" }, 412);
            },
          },
        });
        if (kind === "printer") await user.click(screen.getByRole("tab", { name: /Printers/ }));
        await openProfileRows();
        const label = kind === "filament" ? "Filament" : "Printer";
        const name = await screen.findByRole("textbox", { name: `${label} preset name 1` });
        await user.type(name, " draft");
        app.route({
          [`GET /api/v1/${kind}-profiles`]: json([
            { ...(kind === "filament" ? aFilamentProfile() : aPrinterProfile()), edit_version: 7 },
          ]),
        });
        await act(async () =>
          app.client.invalidateQueries({
            queryKey: kind === "filament" ? queryKeys.filamentProfiles : queryKeys.printerProfiles,
          }),
        );
        await user.click(screen.getByRole("heading", { name: `${label} presets` }));
        await screen.findByRole("button", { name: "Review current values" });
        expect(headers.get("If-Match")).toBe(
          `"${kind}-profile-1-e${anEditingBase().edit_epoch}-v1"`,
        );
        expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
      },
    );

    it("keeps a pending profile locked after an earlier saved indicator expires", async () => {
      let current = aFilamentProfile();
      const pending = Promise.withResolvers<Response>();
      let writes = 0;
      await renderCard({
        routes: {
          "GET /api/v1/filament-profiles": () => json([current]),
          "PATCH /api/v1/filament-profiles/1": () => {
            writes += 1;
            if (writes === 1) {
              current = aFilamentProfile({ name: "First", edit_version: 2 });
              return json(current);
            }
            return pending.promise;
          },
        },
      });
      const name = await screen.findByRole("textbox", { name: "Filament preset name 1" });
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
      try {
        await user.clear(name);
        await user.type(name, "First");
        await user.click(screen.getByRole("heading", { name: "Filament presets" }));
        await waitFor(() => expect(name).toBeEnabled());
        await user.clear(name);
        await user.type(name, "Second");
        await user.click(screen.getByRole("heading", { name: "Filament presets" }));
        await waitFor(() => expect(writes).toBe(2));
        expect(name).toBeDisabled();
        await act(async () => vi.advanceTimersByTimeAsync(1600));
        expect(name).toBeDisabled();
      } finally {
        current = aFilamentProfile({ name: "Second", edit_version: 3 });
        await act(async () => {
          pending.resolve(json(current));
          await pending.promise;
        });
        vi.useRealTimers();
      }
    });

    it.each(["filament", "printer"] as const)(
      "cancels saved feedback timers when the %s card leaves",
      async (kind) => {
        const saved =
          kind === "filament"
            ? aFilamentProfile({ name: "Saved preset", edit_version: 2 })
            : aPrinterProfile({ name: "Saved preset", edit_version: 2 });
        const app = await renderCard({
          routes: { [`PATCH /api/v1/${kind}-profiles/1`]: json(saved) },
        });
        // Cache retention belongs to Query; isolate the card's feedback timers.
        app.client.setDefaultOptions({
          ...app.client.getDefaultOptions(),
          mutations: { gcTime: Infinity },
        });
        app.rerender(<FilamentProfilesCard />);
        if (kind === "printer")
          await userEvent.click(screen.getByRole("tab", { name: /Printers/ }));
        await openProfileRows();
        const label = kind === "filament" ? "Filament" : "Printer";
        const name = await screen.findByRole("textbox", { name: `${label} preset name 1` });
        vi.useFakeTimers({ shouldAdvanceTime: true });
        const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
        try {
          await user.clear(name);
          await user.type(name, saved.name);
          await user.click(screen.getByRole("heading", { name: `${label} presets` }));
          await screen.findByRole("status", { name: "Saved" });

          app.unmount();
          app.client.clear();
          expect(vi.getTimerCount()).toBe(0);
        } finally {
          app.unmount();
          app.client.clear();
          vi.useRealTimers();
        }
      },
    );

    it.each(["filament", "printer"] as const)(
      "ignores a late %s save receipt after the card leaves",
      async (kind) => {
        const pending = Promise.withResolvers<Response>();
        const saved =
          kind === "filament"
            ? aFilamentProfile({ name: "Late receipt", edit_version: 2 })
            : aPrinterProfile({ name: "Late receipt", edit_version: 2 });
        const queryKey =
          kind === "filament" ? queryKeys.filamentProfiles : queryKeys.printerProfiles;
        const app = await renderCard({
          routes: { [`PATCH /api/v1/${kind}-profiles/1`]: () => pending.promise },
        });
        // Cache retention belongs to Query; isolate the card's feedback timers.
        app.client.setDefaultOptions({
          ...app.client.getDefaultOptions(),
          mutations: { gcTime: Infinity },
        });
        app.rerender(<FilamentProfilesCard />);
        if (kind === "printer")
          await userEvent.click(screen.getByRole("tab", { name: /Printers/ }));
        await openProfileRows();
        const label = kind === "filament" ? "Filament" : "Printer";
        const name = await screen.findByRole("textbox", { name: `${label} preset name 1` });
        vi.useFakeTimers({ shouldAdvanceTime: true });
        const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
        try {
          await user.clear(name);
          await user.type(name, saved.name);
          await user.click(screen.getByRole("heading", { name: `${label} presets` }));
          await waitFor(() => expect(app.requestsWithMethod("PATCH")).toHaveLength(1));
          expect(name).toBeDisabled();
          app.unmount();

          await act(async () => {
            pending.resolve(json(saved));
            await pending.promise;
          });
          await waitFor(() => expect(app.client.getQueryData(queryKey)).toEqual([saved]));
          app.client.clear();
          expect(vi.getTimerCount()).toBe(0);
        } finally {
          app.unmount();
          app.client.clear();
          vi.useRealTimers();
        }
      },
    );

    it.each(["filament", "printer"] as const)(
      "keeps renewed %s saved feedback for its own interval",
      async (kind) => {
        const first =
          kind === "filament"
            ? aFilamentProfile({ name: "First receipt", edit_version: 2 })
            : aPrinterProfile({ name: "First receipt", edit_version: 2 });
        const second = { ...first, name: "Second receipt", edit_version: 3 };
        const app = await renderCard({
          routes: { [`PATCH /api/v1/${kind}-profiles/1`]: json(first) },
        });
        if (kind === "printer")
          await userEvent.click(screen.getByRole("tab", { name: /Printers/ }));
        await openProfileRows();
        const label = kind === "filament" ? "Filament" : "Printer";
        const name = await screen.findByRole("textbox", { name: `${label} preset name 1` });
        vi.useFakeTimers({ shouldAdvanceTime: true });
        const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
        try {
          await user.clear(name);
          await user.type(name, first.name);
          await user.click(screen.getByRole("heading", { name: `${label} presets` }));
          await screen.findByRole("status", { name: "Saved" });
          await act(async () => vi.advanceTimersByTimeAsync(1000));
          app.route({ [`PATCH /api/v1/${kind}-profiles/1`]: json(second) });

          await user.clear(name);
          await user.type(name, second.name);
          await user.click(screen.getByRole("heading", { name: `${label} presets` }));
          await waitFor(() => expect(name).toBeEnabled());
          expect(app.requestsWithMethod("PATCH")).toHaveLength(2);
          await act(async () => vi.advanceTimersByTimeAsync(600));
          expect(screen.getByRole("status", { name: "Saved" })).toBeVisible();
          await act(async () => vi.advanceTimersByTimeAsync(900));
          expect(screen.queryByRole("status", { name: "Saved" })).not.toBeInTheDocument();
        } finally {
          app.unmount();
          app.client.clear();
          vi.useRealTimers();
        }
      },
    );

    it("clears obsolete filament validation after adopting current values", async () => {
      const user = userEvent.setup();
      const app = await renderCard({
        routes: { "PATCH /api/v1/filament-profiles/1": json({ detail: "edit_conflict" }, 412) },
      });
      await user.type(
        await screen.findByRole("textbox", { name: "Filament preset name 1" }),
        " draft",
      );
      await user.click(screen.getByRole("heading", { name: "Filament presets" }));
      const review = await screen.findByRole("button", { name: "Review current values" });
      app.route({ "GET /api/v1/filament-profiles": json([aFilamentProfile({ edit_version: 2 })]) });
      await user.click(review);
      const cost = screen.getByRole("textbox", { name: "Filament cost per kg 1" });
      await user.clear(cost);
      await user.type(cost, "-1");
      await user.click(screen.getByRole("button", { name: "Save revised changes" }));
      expect(cost).toHaveAttribute("aria-invalid", "true");
      await user.click(screen.getByRole("button", { name: "Use current values" }));
      expect(cost).toHaveValue("24.5");
      expect(cost).toHaveAttribute("aria-invalid", "false");
      expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
    });

    it.each(["filament", "printer"] as const)(
      "requires adoption of a different %s history",
      async (kind) => {
        const user = userEvent.setup();
        const app = await renderCard({
          routes: { [`PATCH /api/v1/${kind}-profiles/1`]: json({ detail: "edit_conflict" }, 412) },
        });
        if (kind === "printer") await user.click(screen.getByRole("tab", { name: /Printers/ }));
        await openProfileRows();
        const label = kind === "filament" ? "Filament" : "Printer";
        const name = await screen.findByRole("textbox", { name: `${label} preset name 1` });
        await user.type(name, " draft");
        await user.click(screen.getByRole("heading", { name: `${label} presets` }));
        const review = await screen.findByRole("button", { name: "Review current values" });
        app.route({
          [`GET /api/v1/${kind}-profiles`]: json([
            {
              ...(kind === "filament" ? aFilamentProfile() : aPrinterProfile()),
              edit_epoch: "f".repeat(32),
              name: "New history",
            },
          ]),
        });
        await user.click(review);
        expect(await screen.findByRole("button", { name: "Save revised changes" })).toBeDisabled();
        expect(
          screen.getByText(
            "Preset history changed. Use current values before starting another edit.",
          ),
        ).toBeVisible();
        await user.click(screen.getByRole("button", { name: "Use current values" }));
        expect(name).toHaveValue("New history");
        expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
      },
    );

    it.each(["filament", "printer"] as const)(
      "adopts an uncertain %s save without another write",
      async (kind) => {
        const user = userEvent.setup();
        const app = await renderCard({
          routes: {
            [`PATCH /api/v1/${kind}-profiles/1`]: () =>
              Promise.reject(new TypeError("Failed to fetch")),
          },
        });
        if (kind === "printer") await user.click(screen.getByRole("tab", { name: /Printers/ }));
        await openProfileRows();
        const label = kind === "filament" ? "Filament" : "Printer";
        const name = await screen.findByRole("textbox", { name: `${label} preset name 1` });
        await user.clear(name);
        await user.type(name, "Possibly saved");
        await user.click(screen.getByRole("heading", { name: `${label} presets` }));
        const review = await screen.findByRole("button", { name: "Review current values" });
        const current = {
          ...(kind === "filament" ? aFilamentProfile() : aPrinterProfile()),
          edit_version: 2,
          name: "Possibly saved",
        };
        app.route({ [`GET /api/v1/${kind}-profiles`]: json([current]) });
        await user.click(review);
        await user.click(await screen.findByRole("button", { name: "Use current values" }));
        expect(name).toHaveValue("Possibly saved");
        expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
        expect(
          screen.queryByRole("button", { name: "Save revised changes" }),
        ).not.toBeInTheDocument();
      },
    );

    it.each(["filament", "printer"] as const)(
      "retires a pending %s review with its session",
      async (kind) => {
        const user = userEvent.setup();
        const app = await renderCard({
          routes: { [`PATCH /api/v1/${kind}-profiles/1`]: json({ detail: "edit_conflict" }, 412) },
        });
        if (kind === "printer") await user.click(screen.getByRole("tab", { name: /Printers/ }));
        await openProfileRows();
        const label = kind === "filament" ? "Filament" : "Printer";
        await user.type(
          await screen.findByRole("textbox", { name: `${label} preset name 1` }),
          " draft",
        );
        await user.click(screen.getByRole("heading", { name: `${label} presets` }));
        const review = await screen.findByRole("button", { name: "Review current values" });
        const pending = Promise.withResolvers<Response>();
        let signal: AbortSignal | null | undefined;
        app.route({
          [`GET /api/v1/${kind}-profiles`]: (_url, init) => {
            signal = init?.signal;
            return pending.promise;
          },
        });
        // The conflict panel can render before the save's busy state retires.
        // Start the review only when the user can activate its button.
        await waitFor(() => expect(review).toBeEnabled());
        await user.click(review);
        await waitFor(() => expect(signal).toBeDefined());
        await act(async () => {
          app.unmount();
          clearLogin();
          pending.resolve(
            json([
              {
                ...(kind === "filament" ? aFilamentProfile() : aPrinterProfile()),
                name: "Retired values",
                edit_version: 2,
              },
            ]),
          );
          await pending.promise;
        });
        expect(signal?.aborted).toBe(true);
        expect(
          app.client.getQueryData(
            kind === "filament" ? queryKeys.filamentProfiles : queryKeys.printerProfiles,
          ),
        ).toBeUndefined();
        expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
      },
    );

    it.each(["filament", "printer"] as const)(
      "retains a newer %s row across a delayed acknowledgement",
      async (kind) => {
        const user = userEvent.setup();
        const pending = Promise.withResolvers<Response>();
        const app = await renderCard({
          routes: { [`PATCH /api/v1/${kind}-profiles/1`]: () => pending.promise },
        });
        if (kind === "printer") await user.click(screen.getByRole("tab", { name: /Printers/ }));
        await openProfileRows();
        const label = kind === "filament" ? "Filament" : "Printer";
        const name = await screen.findByRole("textbox", { name: `${label} preset name 1` });
        await user.type(name, " draft");
        await user.click(screen.getByRole("heading", { name: `${label} presets` }));
        await waitFor(() => expect(app.requestsWithMethod("PATCH")).toHaveLength(1));
        const newer = {
          ...(kind === "filament" ? aFilamentProfile() : aPrinterProfile()),
          edit_version: 3,
          name: "Newest profile",
        };
        app.route({ [`GET /api/v1/${kind}-profiles`]: json([newer]) });
        await act(async () => {
          app.client.setQueryData(
            kind === "filament" ? queryKeys.filamentProfiles : queryKeys.printerProfiles,
            [newer],
          );
          pending.resolve(json({ ...newer, edit_version: 2, name: "Earlier receipt" }));
          await pending.promise;
        });
        await waitFor(() => expect(name).toHaveValue("Newest profile"));
        expect(
          app.client.getQueryData(
            kind === "filament" ? queryKeys.filamentProfiles : queryKeys.printerProfiles,
          ),
        ).toEqual([newer]);
      },
    );

    it.each(["filament", "printer"] as const)(
      "validates a revised %s numeric draft",
      async (kind) => {
        const user = userEvent.setup();
        const app = await renderCard({
          routes: { [`PATCH /api/v1/${kind}-profiles/1`]: json({ detail: "edit_conflict" }, 412) },
        });
        if (kind === "printer") await user.click(screen.getByRole("tab", { name: /Printers/ }));
        await openProfileRows();
        const label = kind === "filament" ? "Filament" : "Printer";
        await user.type(
          await screen.findByRole("textbox", { name: `${label} preset name 1` }),
          " draft",
        );
        await user.click(screen.getByRole("heading", { name: `${label} presets` }));
        const review = await screen.findByRole("button", { name: "Review current values" });
        app.route({
          [`GET /api/v1/${kind}-profiles`]: json([
            { ...(kind === "filament" ? aFilamentProfile() : aPrinterProfile()), edit_version: 2 },
          ]),
        });
        await user.click(review);
        if (kind === "printer") {
          await user.selectOptions(
            screen.getByRole("combobox", { name: "Printer nozzle diameter 1" }),
            screen.getByRole("option", { name: "Custom nozzle diameter (mm)" }),
          );
        }
        const input = screen.getByRole("textbox", {
          name: kind === "filament" ? "Filament cost per kg 1" : "Custom nozzle diameter (mm)",
        });
        await user.clear(input);
        await user.type(input, "-1");
        await user.click(screen.getByRole("button", { name: "Save revised changes" }));
        expect(input).toHaveValue("-1");
        expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
      },
    );

    it.each([
      { kind: "filament", failure: "denied" },
      { kind: "filament", failure: "deleted" },
      { kind: "printer", failure: "denied" },
      { kind: "printer", failure: "deleted" },
    ])("retires a $failure $kind profile review", async ({ kind, failure }) => {
      const user = userEvent.setup();
      const app = await renderCard({
        routes: { [`PATCH /api/v1/${kind}-profiles/1`]: json({ detail: "edit_conflict" }, 412) },
      });
      if (kind === "printer") await user.click(screen.getByRole("tab", { name: /Printers/ }));
      await openProfileRows();
      const label = kind === "filament" ? "Filament" : "Printer";
      await user.type(
        await screen.findByRole("textbox", { name: `${label} preset name 1` }),
        " draft",
      );
      await user.click(screen.getByRole("heading", { name: `${label} presets` }));
      const review = await screen.findByRole("button", { name: "Review current values" });
      app.route({
        [`GET /api/v1/${kind}-profiles`]:
          failure === "denied" ? json({ detail: "permission_denied" }, 403) : json([]),
      });
      await user.click(review);
      await waitFor(() =>
        expect(
          screen.queryByRole("textbox", { name: `${label} preset name 1` }),
        ).not.toBeInTheDocument(),
      );
      expect(
        screen.queryByRole("button", { name: "Save revised changes" }),
      ).not.toBeInTheDocument();
      expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
    });

    it("refuses a reviewed filament that now belongs to Spoolman", async () => {
      const user = userEvent.setup();
      const app = await renderCard({
        routes: {
          "PATCH /api/v1/filament-profiles/1": json({ detail: "filament_profile_linked" }, 409),
        },
      });
      const name = await screen.findByRole("textbox", { name: "Filament preset name 1" });
      await user.type(name, " draft");
      await user.click(screen.getByRole("heading", { name: "Filament presets" }));
      const review = await screen.findByRole("button", { name: "Review current values" });
      app.route({
        "GET /api/v1/filament-profiles": json([
          aFilamentProfile({ edit_version: 2, spoolman_filament_id: 42 }),
        ]),
      });
      await user.click(review);
      expect(await screen.findByRole("button", { name: "Save revised changes" })).toBeDisabled();
      expect(name).toBeDisabled();
      expect(name).toHaveValue("Everyday PLA draft");
      expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
    });

    it.each(["filament", "printer"] as const)(
      "preserves a conflicting %s profile draft for explicit review",
      async (kind) => {
        const user = userEvent.setup();
        const app = await renderCard({
          routes: {
            [`PATCH /api/v1/${kind}-profiles/1`]: json({ detail: "edit_conflict" }, 412),
          },
        });
        if (kind === "printer") await user.click(screen.getByRole("tab", { name: /Printers/ }));
        await openProfileRows();
        const label = kind === "filament" ? "Filament" : "Printer";
        const name = await screen.findByRole("textbox", { name: `${label} preset name 1` });
        await user.clear(name);
        await user.type(name, "My draft");
        await user.click(screen.getByRole("heading", { name: `${label} presets` }));
        const editor = screen.getByRole("dialog", { name: `Edit ${kind} preset` });
        await within(editor).findByRole("button", { name: "Review current values" });
        expect(name).toHaveValue("My draft");
        await user.click(name);
        await user.click(screen.getByRole("heading", { name: `${label} presets` }));
        expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
        const current = {
          ...(kind === "filament" ? aFilamentProfile() : aPrinterProfile()),
          edit_version: 2,
          notes: "Other editor notes",
        };
        app.route({ [`GET /api/v1/${kind}-profiles`]: json([current]) });
        await user.click(within(editor).getByRole("button", { name: "Review current values" }));
        expect(
          await within(screen.getByRole("status", { name: "Current preset values" })).findByText(
            "Other editor notes",
          ),
        ).toBeVisible();
        const saved = { ...current, edit_version: 3, name: "My draft" };
        let revisedHeaders = new Headers();
        app.route({
          [`PATCH /api/v1/${kind}-profiles/1`]: (_url, init) => {
            revisedHeaders = new Headers(init?.headers);
            return json(saved);
          },
          [`GET /api/v1/${kind}-profiles`]: json([saved]),
        });
        await user.click(within(editor).getByRole("button", { name: "Save revised changes" }));
        await waitFor(() => expect(app.requestsWithMethod("PATCH")).toHaveLength(2));
        const revised = app.requestsWithMethod("PATCH")[1];
        expect(revisedHeaders.get("If-Match")).toBe(
          `"${kind}-profile-1-e${current.edit_epoch}-v2"`,
        );
        expect(JSON.parse(revised.body)).toEqual({ name: "My draft" });
        await waitFor(() =>
          expect(
            screen.queryByRole("button", { name: "Save revised changes" }),
          ).not.toBeInTheDocument(),
        );
        expect(screen.getByRole("textbox", { name: `${label} notes 1` })).toHaveValue(
          "Other editor notes",
        );
      },
    );

    it("saves a changed field when the row is left", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = await renderCard({
        routes: {
          "PATCH /api/v1/filament-profiles/1": json(
            aFilamentProfile({ name: "PETG", edit_version: 2 }),
          ),
        },
      });
      const name = await screen.findByLabelText("Filament preset name 1");

      await user.clear(name);
      await user.type(name, "PETG");
      // The row saves when focus leaves the *row*, not the field — tabbing to
      // the next input in the same row is still editing.
      await user.click(screen.getByText("Filament presets"));

      await waitFor(() =>
        expect(
          requestsWithMethod("PATCH").some((call) => call.url.includes("filament-profiles/1")),
        ).toBe(true),
      );
    });

    it("publishes the authoritative saved filament row", async () => {
      const user = userEvent.setup();
      let current = aFilamentProfile();
      const app = await renderCard({
        routes: {
          "GET /api/v1/filament-profiles": () => json([current]),
          "PATCH /api/v1/filament-profiles/1": () => {
            current = aFilamentProfile({ name: "Server normalized name", edit_version: 2 });
            return json(current);
          },
        },
      });
      const name = await screen.findByRole("textbox", { name: "Filament preset name 1" });
      await user.clear(name);
      await user.type(name, "typed name");

      await user.click(screen.getByRole("heading", { name: "Filament presets" }));

      await waitFor(() => expect(name).toHaveValue("Server normalized name"));
      expect(app.client.getQueryData(queryKeys.filamentProfiles)).toEqual([current]);
    });

    it("blocks duplicate autosave while a filament row is pending", async () => {
      let respond!: (response: Response) => void;
      const pending = new Promise<Response>((resolve) => {
        respond = resolve;
      });
      const user = userEvent.setup();
      const app = await renderCard({
        routes: { "PATCH /api/v1/filament-profiles/1": () => pending },
      });
      const name = await screen.findByRole("textbox", { name: "Filament preset name 1" });
      await user.type(name, " edited");

      await user.click(screen.getByRole("heading", { name: "Filament presets" }));

      await waitFor(() => expect(app.requestsWithMethod("PATCH")).toHaveLength(1));
      expect(name).toBeDisabled();
      await act(async () => {
        respond(json(aFilamentProfile({ name: "Everyday PLA edited", edit_version: 2 })));
        await pending;
      });
    });

    it("keeps a confirmed profile save across a late catalog read", async () => {
      let respond!: (response: Response) => void;
      let signal: AbortSignal | null | undefined;
      const pending = new Promise<Response>((resolve) => {
        respond = resolve;
      });
      const user = userEvent.setup();
      const app = await renderCard();
      const name = await screen.findByRole("textbox", { name: "Filament preset name 1" });
      await user.type(name, " edited");
      app.route({
        "GET /api/v1/filament-profiles": (_url, init) => {
          signal = init?.signal;
          return pending;
        },
      });
      const refresh = app.client.invalidateQueries({ queryKey: queryKeys.filamentProfiles });
      await waitFor(() => expect(signal).toBeDefined());
      const saved = aFilamentProfile({ name: "Authoritative saved name", edit_version: 2 });
      app.route({
        "GET /api/v1/filament-profiles": json([saved]),
        "PATCH /api/v1/filament-profiles/1": json(saved),
      });

      await user.click(screen.getByRole("heading", { name: "Filament presets" }));
      await waitFor(() => expect(name).toHaveValue(saved.name));
      expect(signal?.aborted).toBe(true);
      await act(async () => {
        respond(json([aFilamentProfile({ name: "Stale name" })]));
        await pending;
        await refresh;
      });

      expect(name).toHaveValue(saved.name);
      expect(app.client.getQueryData(queryKeys.filamentProfiles)).toEqual([saved]);
    });

    it("never starts a retired gesture after delayed preparation", async () => {
      const user = userEvent.setup();
      const app = await renderCard({
        routes: { "PATCH /api/v1/filament-profiles/1": json(aFilamentProfile()) },
      });
      const name = await screen.findByRole("textbox", { name: "Filament preset name 1" });
      await user.type(name, " edited");
      let resume!: () => void;
      const paused = new Promise<void>((resolve) => {
        resume = resolve;
      });
      const spy = vi.spyOn(app.client, "cancelQueries").mockImplementationOnce(() => paused);

      await user.click(screen.getByRole("heading", { name: "Filament presets" }));
      await waitFor(() => expect(spy).toHaveBeenCalledTimes(2));
      await act(async () => {
        // The real AuthProvider retires the feature subtree with the incarnation.
        app.unmount();
        clearLogin();
        resume();
        await paused;
      });

      expect(app.requestsWithMethod("PATCH")).toHaveLength(0);
      expect(app.client.getQueriesData({ queryKey: queryKeys.filamentProfiles })).toEqual([]);
      spy.mockRestore();
    });

    it("does not publish a retired profile save after delayed cancellation", async () => {
      const user = userEvent.setup();
      const app = await renderCard({
        routes: {
          "PATCH /api/v1/filament-profiles/1": json(
            aFilamentProfile({ name: "Saved", edit_version: 2 }),
          ),
        },
      });
      const name = await screen.findByRole("textbox", { name: "Filament preset name 1" });
      await user.type(name, " edited");
      let resume!: () => void;
      const paused = new Promise<void>((resolve) => {
        resume = resolve;
      });
      const cancel = app.client.cancelQueries.bind(app.client);
      const spy = vi
        .spyOn(app.client, "cancelQueries")
        .mockImplementationOnce(cancel)
        .mockImplementationOnce(cancel)
        .mockImplementationOnce(() => paused);

      await user.click(screen.getByRole("heading", { name: "Filament presets" }));
      await waitFor(() => expect(spy).toHaveBeenCalledTimes(4));
      await act(async () => {
        // The real AuthProvider retires the feature subtree with the incarnation.
        app.unmount();
        clearLogin();
        resume();
        await paused;
      });

      await waitFor(() =>
        expect(app.client.getQueriesData({ queryKey: queryKeys.filamentProfiles })).toEqual([]),
      );
      expect(app.client.getQueriesData({ queryKey: queryKeys.printerProfiles })).toEqual([]);
      expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
      spy.mockRestore();
    });

    it("saves nothing when the row is left unchanged", async () => {
      // Blur fires on every pass through a row, so an unconditional save would
      // rewrite every preset a user merely scrolled past.
      const user = userEvent.setup();
      const { requestsWithMethod } = await renderCard();
      const name = await screen.findByLabelText("Filament preset name 1");

      await user.click(name);
      await user.click(screen.getByText("Filament presets"));

      expect(requestsWithMethod("PATCH")).toHaveLength(0);
    });

    it("asks before deleting a filament preset", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = await renderCard({
        routes: { "DELETE /api/v1/filament-profiles/1": json(null, 204) },
      });
      await screen.findByLabelText("Filament preset name 1");

      await user.click(
        within(screen.getByRole("dialog", { name: "Edit filament preset" })).getByRole("button", {
          name: /Delete filament preset/,
        }),
      );

      expect(requestsWithMethod("DELETE")).toHaveLength(0);
      expect(screen.getByRole("dialog", { name: "Delete filament preset?" })).toBeInTheDocument();
    });
  });

  describe("when Spoolman owns the presets", () => {
    it("marks a synced preset as such", async () => {
      await renderCard({
        spoolman: true,
        filaments: [aFilamentProfile({ spoolman_filament_id: 7 })],
      });

      expect(await screen.findByText("Synced")).toBeInTheDocument();
    });

    it("refuses to edit a synced preset locally", async () => {
      // A local edit would be overwritten on the next sync, with nothing said.
      await renderCard({
        spoolman: true,
        filaments: [aFilamentProfile({ spoolman_filament_id: 7 })],
      });

      expect(await screen.findByLabelText("Filament preset name 1")).toBeDisabled();
    });

    it("offers to pull the presets from Spoolman", async () => {
      await renderCard({ spoolman: true });

      expect(await screen.findByRole("button", { name: /Sync|Import/ })).toBeInTheDocument();
    });

    it("offers no sync when Spoolman is not configured", async () => {
      await renderCard();

      await screen.findByText("Filament presets");
      expect(screen.queryByRole("button", { name: /Sync from Spoolman/ })).toBeNull();
    });
  });

  describe("syncing from Spoolman", () => {
    it("offers no sync when Spoolman is not configured", async () => {
      // The button would 400; a control that only fails reads as the feature
      // being broken rather than absent.
      await renderCard();

      await screen.findByText("Filament presets");
      expect(screen.getByRole("button", { name: /Sync Spoolman/ })).toBeDisabled();
    });

    it("pulls the filaments Spoolman knows about", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = await renderCard({
        spoolman: true,
        routes: {
          "POST /api/v1/spoolman/sync-filaments": json({ created: 2, updated: 1, adopted: 0 }),
        },
      });
      await screen.findByText("Filament presets");

      await user.click(screen.getByRole("button", { name: /Sync Spoolman/ }));

      await waitFor(() =>
        expect(requestsWithMethod("POST").some((call) => call.url.includes("sync-filaments"))).toBe(
          true,
        ),
      );
    });

    it("says what the sync changed", async () => {
      // "Synced" alone leaves the operator unsure whether anything moved.
      const user = userEvent.setup();
      await renderCard({
        spoolman: true,
        routes: {
          "POST /api/v1/spoolman/sync-filaments": json({ created: 2, updated: 1, adopted: 0 }),
        },
      });
      await screen.findByText("Filament presets");

      await user.click(screen.getByRole("button", { name: /Sync Spoolman/ }));

      expect(await screen.findByText(/2 added, 1 updated/)).toBeInTheDocument();
    });

    it("preserves a local draft when Spoolman refreshes the catalog", async () => {
      const user = userEvent.setup();
      const app = await renderCard({
        spoolman: true,
        routes: {
          "POST /api/v1/spoolman/sync-filaments": json({
            created: 0,
            updated: 1,
            adopted: 0,
            unlinked: 0,
          }),
        },
      });
      const name = await screen.findByRole("textbox", { name: "Filament preset name 1" });
      fireEvent.change(name, { target: { value: "Local draft" } });
      app.route({
        "GET /api/v1/filament-profiles": json([aFilamentProfile({ name: "Remote sync" })]),
      });

      await user.click(screen.getByRole("button", { name: /Sync Spoolman/ }));

      await waitFor(() =>
        expect(app.client.getQueryData(queryKeys.filamentProfiles)).toEqual([
          aFilamentProfile({ name: "Remote sync" }),
        ]),
      );
      expect(name).toHaveValue("Local draft");
      expect(
        app.requestsWithMethod("GET").filter((call) => call.url.endsWith("/filament-profiles")),
      ).toHaveLength(2);
    });

    it("surfaces a Spoolman that could not be reached", async () => {
      const user = userEvent.setup();
      await renderCard({
        spoolman: true,
        routes: {
          "POST /api/v1/spoolman/sync-filaments": json({ detail: "spoolman_unreachable" }, 502),
        },
      });
      await screen.findByText("Filament presets");

      await user.click(screen.getByRole("button", { name: /Sync Spoolman/ }));

      expect(await screen.findByRole("alert")).toHaveTextContent("Spoolman unreachable.");
    });
  });

  describe("removing a preset", () => {
    it("removes the filament preset the user chose", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = await renderCard({
        routes: { "DELETE /api/v1/filament-profiles/1": json(null, 204) },
      });
      await screen.findByText("Filament presets");

      await user.click(
        within(screen.getByRole("dialog", { name: "Edit filament preset" })).getByRole("button", {
          name: "Delete filament preset Everyday PLA",
        }),
      );
      await user.click(
        within(screen.getByRole("dialog", { name: "Delete filament preset?" })).getByRole(
          "button",
          { name: "Delete preset" },
        ),
      );

      await waitFor(() =>
        expect(
          requestsWithMethod("DELETE").some((call) => call.url.endsWith("/filament-profiles/1")),
        ).toBe(true),
      );
    });

    it("removes the printer preset the user chose", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = await renderCard({
        routes: { "DELETE /api/v1/printer-profiles/1": json(null, 204) },
      });
      await screen.findByText("Filament presets");
      await user.click(screen.getByRole("tab", { name: /Printers/ }));
      await openProfileRows();

      await user.click(
        within(screen.getByRole("dialog", { name: "Edit printer preset" })).getByRole("button", {
          name: "Delete printer preset Voron 2.4 — 0.4 mm",
        }),
      );
      await user.click(
        within(screen.getByRole("dialog", { name: "Delete printer preset?" })).getByRole("button", {
          name: "Delete preset",
        }),
      );

      await waitFor(() =>
        expect(
          requestsWithMethod("DELETE").some((call) => call.url.endsWith("/printer-profiles/1")),
        ).toBe(true),
      );
    });

    it("surfaces a preset the server would not remove", async () => {
      // A preset in use by a revision cannot go; silently leaving it on screen
      // reads as the button not working.
      const user = userEvent.setup();
      await renderCard({
        routes: {
          "DELETE /api/v1/filament-profiles/1": json({ detail: "profile_in_use" }, 409),
        },
      });
      await user.click(
        within(screen.getByRole("dialog", { name: "Edit filament preset" })).getByRole("button", {
          name: "Delete filament preset Everyday PLA",
        }),
      );
      await user.click(
        within(screen.getByRole("dialog", { name: "Delete filament preset?" })).getByRole(
          "button",
          { name: "Delete preset" },
        ),
      );

      expect(await screen.findByRole("alert")).toHaveTextContent("Profile in use.");
    });
  });

  describe("creating a printer preset", () => {
    it.each(["0,65", "0.65"])("creates a printer preset with custom nozzle %s", async (input) => {
      const app = await renderCard({
        at: "/profiles?tab=printers",
        expand: false,
        routes: { "POST /api/v1/printer-profiles": json(aPrinterProfile({ id: 2 })) },
      });
      await userEvent.click(screen.getByRole("button", { name: "New printer preset" }));
      const dialog = within(screen.getByRole("dialog", { name: "New printer preset" }));
      await userEvent.type(dialog.getByRole("textbox", { name: "Name" }), "Workshop");
      const nozzle = dialog.getByRole("combobox", { name: "Nozzle diameter" });
      await userEvent.selectOptions(
        nozzle,
        dialog.getByRole("option", { name: "Custom nozzle diameter (mm)" }),
      );
      fireEvent.change(dialog.getByLabelText("Custom nozzle diameter (mm)"), {
        target: { value: input },
      });
      await userEvent.click(dialog.getByRole("button", { name: "Add preset" }));

      await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
      expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toMatchObject({
        nozzle_diameter_mm: 0.65,
      });
    });
    it("saves catalog hardware with operating cost defaults", async () => {
      const user = userEvent.setup();
      const app = await renderCard({
        at: "/profiles?tab=printers",
        expand: false,
        routes: {
          "POST /api/v1/printer-profiles": json(aPrinterProfile({ id: 2, name: "Workshop" }), 201),
        },
      });
      await user.click(screen.getByRole("button", { name: "New printer preset" }));
      const dialog = within(screen.getByRole("dialog", { name: "New printer preset" }));
      await user.type(dialog.getByRole("textbox", { name: "Name" }), "Workshop");
      await user.selectOptions(
        dialog.getByRole("combobox", { name: "Printer model" }),
        "Bambu Lab A1",
      );
      await user.selectOptions(dialog.getByRole("combobox", { name: "Nozzle diameter" }), "0.6");
      expect(dialog.getByRole("link", { name: "Published average of 95 W for PLA" })).toBeVisible();
      expect(dialog.getByLabelText("Expected lifetime (print hours)")).toHaveAttribute(
        "placeholder",
        "5000",
      );
      fireEvent.change(dialog.getByLabelText(/Purchase cost/), { target: { value: "500" } });
      await user.click(dialog.getByRole("button", { name: "Add preset" }));

      const [write] = app.requestsWithMethod("POST");
      expect(JSON.parse(write?.body ?? "{}")).toMatchObject({
        printer_model: "Bambu Lab A1",
        nozzle_diameter_mm: 0.6,
        expenses: { lifetime_hours: 5000, power_watts: 95 },
      });
    });

    it("leaves operating costs unset when the user only chooses hardware", async () => {
      const user = userEvent.setup();
      const app = await renderCard({
        at: "/profiles?tab=printers",
        expand: false,
        routes: {
          "POST /api/v1/printer-profiles": json(aPrinterProfile({ id: 2, name: "Workshop" }), 201),
        },
      });
      await user.click(screen.getByRole("button", { name: "New printer preset" }));
      const dialog = within(screen.getByRole("dialog", { name: "New printer preset" }));
      await user.type(dialog.getByRole("textbox", { name: "Name" }), "Workshop");
      await user.selectOptions(
        dialog.getByRole("combobox", { name: "Printer model" }),
        "Prusa MK4S",
      );
      await user.click(dialog.getByRole("button", { name: "Add preset" }));

      const [write] = app.requestsWithMethod("POST");
      expect(JSON.parse(write?.body ?? "{}")).toMatchObject({ printer_model: "Prusa MK4S" });
      expect(JSON.parse(write?.body ?? "{}")).not.toHaveProperty("expenses");
    });

    it("saves operating expenses during initial creation", async () => {
      const user = userEvent.setup();
      const app = await renderCard({
        at: "/profiles?tab=printers",
        expand: false,
        routes: {
          "POST /api/v1/printer-profiles": json(aPrinterProfile({ id: 2, name: "Workshop" }), 201),
        },
      });
      await user.click(screen.getByRole("button", { name: "New printer preset" }));
      const dialog = screen.getByRole("dialog", { name: "New printer preset" });
      await user.type(within(dialog).getByRole("textbox", { name: "Name" }), "Workshop");
      fireEvent.change(within(dialog).getByLabelText(/Purchase cost/), {
        target: { value: "500" },
      });
      fireEvent.change(within(dialog).getByLabelText("Expected lifetime (print hours)"), {
        target: { value: "1000" },
      });
      await user.click(within(dialog).getByRole("button", { name: "Add preset" }));
      await waitFor(() => {
        const request = app
          .requestsWithMethod("POST")
          .find((entry) => entry.url.includes("printer-profiles"));
        expect(JSON.parse(request?.body ?? "{}")).toMatchObject({
          expenses: { acquisition_cost: 500, lifetime_hours: 1000 },
        });
      });
    });

    it("POSTs the preset the user described", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = await renderCard({
        routes: {
          "POST /api/v1/printer-profiles": json(aPrinterProfile({ id: 2, name: "Prusa MK4" })),
        },
      });
      await screen.findByText("Filament presets");
      await user.click(screen.getByRole("tab", { name: /Printers/ }));
      await openProfileRows();
      await user.click(screen.getByRole("button", { name: /New printer/ }));
      await user.type(screen.getByPlaceholderText("Voron 2.4 — 0.4 mm"), "Prusa MK4");

      await user.click(screen.getByRole("button", { name: "Add preset" }));

      await waitFor(() =>
        expect(
          requestsWithMethod("POST").some((call) => call.url.includes("printer-profiles")),
        ).toBe(true),
      );
    });
  });
  describe("editing a printer preset in place", () => {
    it("saves a changed field when the row is left", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = await renderCard({
        routes: {
          "PATCH /api/v1/printer-profiles/1": json(
            aPrinterProfile({ name: "MK4", edit_version: 2 }),
          ),
        },
      });
      await screen.findByText("Filament presets");
      await user.click(screen.getByRole("tab", { name: /Printers/ }));
      await openProfileRows();
      const name = await screen.findByLabelText("Printer preset name 1");

      await user.clear(name);
      await user.type(name, "MK4");
      await user.click(screen.getByText("Printer presets"));

      await waitFor(() =>
        expect(
          requestsWithMethod("PATCH").some((call) => call.url.includes("printer-profiles/1")),
        ).toBe(true),
      );
    });

    it("saves nothing when the row is left unchanged", async () => {
      // Blur fires on every pass through a row, so an unconditional save would
      // rewrite every preset a user merely scrolled past.
      const user = userEvent.setup();
      const { requestsWithMethod } = await renderCard();
      await screen.findByText("Filament presets");
      await user.click(screen.getByRole("tab", { name: /Printers/ }));
      await openProfileRows();
      const name = await screen.findByLabelText("Printer preset name 1");

      await user.click(name);
      await user.click(screen.getByText("Printer presets"));

      expect(requestsWithMethod("PATCH")).toHaveLength(0);
    });

    it.each(["0,65", "0.65"])("saves custom nozzle diameter %s", async (input) => {
      const app = await renderCard({
        at: "/profiles?tab=printers",
        routes: {
          "PATCH /api/v1/printer-profiles/1": json(aPrinterProfile({ nozzle_diameter_mm: 0.65 })),
        },
      });
      const nozzle = screen.getByRole("combobox", { name: "Printer nozzle diameter 1" });
      await userEvent.selectOptions(
        nozzle,
        screen.getByRole("option", { name: "Custom nozzle diameter (mm)" }),
      );
      fireEvent.change(screen.getByLabelText("Custom nozzle diameter (mm)"), {
        target: { value: input },
      });
      await userEvent.click(screen.getByText("Printer presets"));

      await waitFor(() => expect(app.requestsWithMethod("PATCH")).toHaveLength(1));
      expect(JSON.parse(app.requestsWithMethod("PATCH")[0].body)).toMatchObject({
        nozzle_diameter_mm: 0.65,
      });
    });

    it.each(["wide", "1.234,56"])("refuses invalid nozzle diameter %s", async (input) => {
      // It is written into every G-code compatibility check; a NaN there
      // silently matches nothing.
      const user = userEvent.setup();
      const { requestsWithMethod } = await renderCard();
      await screen.findByText("Filament presets");
      await user.click(screen.getByRole("tab", { name: /Printers/ }));
      await openProfileRows();
      await user.selectOptions(
        screen.getByRole("combobox", { name: "Printer nozzle diameter 1" }),
        screen.getByRole("option", { name: "Custom nozzle diameter (mm)" }),
      );
      const nozzle = await screen.findByLabelText("Custom nozzle diameter (mm)");

      await user.clear(nozzle);
      await user.type(nozzle, input);
      await user.click(screen.getByText("Printer presets"));

      expect(requestsWithMethod("PATCH")).toHaveLength(0);
    });

    it("surfaces a preset the server would not save", async () => {
      const user = userEvent.setup();
      await renderCard({
        routes: { "PATCH /api/v1/printer-profiles/1": json({ detail: "name_taken" }, 409) },
      });
      await screen.findByText("Filament presets");
      await user.click(screen.getByRole("tab", { name: /Printers/ }));
      await openProfileRows();
      const name = await screen.findByLabelText("Printer preset name 1");

      await user.clear(name);
      await user.type(name, "MK4");
      await user.click(screen.getByText("Printer presets"));

      expect(await screen.findByRole("alert")).toHaveTextContent("Name taken.");
    });
  });

  describe("when a filament preset cannot be saved", () => {
    it("surfaces the server's refusal", async () => {
      const user = userEvent.setup();
      await renderCard({
        routes: { "PATCH /api/v1/filament-profiles/1": json({ detail: "name_taken" }, 409) },
      });
      const name = await screen.findByLabelText("Filament preset name 1");

      await user.clear(name);
      await user.type(name, "PETG");
      await user.click(screen.getByText("Filament presets"));

      expect(await screen.findByRole("alert")).toHaveTextContent("Name taken.");
    });

    it.each(["cheap", "1.234,56", "1,2,3", "0x10"])("refuses invalid cost %s", async (input) => {
      // Cost feeds the statistics page; a NaN there poisons every total.
      const user = userEvent.setup();
      const { requestsWithMethod } = await renderCard();
      const cost = await screen.findByLabelText("Filament cost per kg 1");

      await user.clear(cost);
      await user.type(cost, input);
      await user.click(screen.getByText("Filament presets"));

      expect(requestsWithMethod("PATCH")).toHaveLength(0);
    });

    it("refuses a negative filament cost visibly", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = await renderCard();
      const cost = await screen.findByLabelText("Filament cost per kg 1");

      await user.clear(cost);
      await user.type(cost, "-1");
      await user.click(screen.getByText("Filament presets"));

      expect(await screen.findByText("Cost must be 0 or more.")).toBeVisible();
      expect(cost).toHaveAttribute("aria-invalid", "true");
      expect(requestsWithMethod("PATCH")).toHaveLength(0);
    });
  });
});

describe("Integrated profile settings", () => {
  it("offers settings within the existing tabs", async () => {
    const user = userEvent.setup();
    await renderCard();
    expect(screen.queryByRole("tab", { name: "Detected settings" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("tab", { name: /Printers/ }));
    await openProfileRows();
    expect(screen.getByRole("region", { name: "Settings for Voron 2.4 — 0.4 mm" })).toBeVisible();
  });
});

async function closeProfileEditor() {
  const dialog = screen.getByRole("dialog", { name: /Edit (filament|printer) preset/ });
  await userEvent.click(within(dialog).getByRole("button", { name: "Close" }));
  await waitFor(() =>
    expect(
      screen.queryByRole("dialog", { name: /Edit (filament|printer) preset/ }),
    ).not.toBeInTheDocument(),
  );
}

describe("Profile selection", () => {
  it("does not present a missing usage count as a number", async () => {
    await renderCard({
      expand: false,
      routes: {
        "GET /api/v1/filament-profiles": json([{ ...aFilamentProfile(), usage_count: undefined }]),
      },
    });
    expect(await screen.findByRole("heading", { name: "Everyday PLA" })).toBeVisible();
    expect(screen.queryByText(/undefined|NaN/)).not.toBeInTheDocument();
  });
  it("shows the selected preset's real facts beside the list", async () => {
    const user = userEvent.setup();
    await renderCard({
      expand: false,
      filaments: [
        aFilamentProfile({ id: 1, name: "Everyday PLA", material_type: "PLA" }),
        aFilamentProfile({ id: 2, name: "Workshop PETG", material_type: "PETG" }),
      ],
    });
    const details = await screen.findByRole("complementary");
    expect(within(details).getByText("Everyday PLA")).toBeVisible();
    expect(within(details).getByText("PLA")).toBeVisible();
    await user.click(await screen.findByRole("button", { name: /^Workshop PETG/ }));
    expect(within(details).getByText("Workshop PETG")).toBeVisible();
    expect(within(details).getByText("PETG")).toBeVisible();
  });
  it("shows the first profile's settings without opening its editor", async () => {
    await renderCard({ expand: false });
    expect(await screen.findByRole("heading", { name: "Everyday PLA" })).toBeVisible();
    expect(screen.getByRole("button", { name: /^Everyday PLA/ })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(screen.getByRole("region", { name: "Settings for Everyday PLA" })).toBeVisible();
    expect(
      screen.queryByRole("textbox", { name: "Filament preset name 1" }),
    ).not.toBeInTheDocument();
  });
  it("opens the selected profile editor using the keyboard", async () => {
    const user = userEvent.setup();
    await renderCard({
      expand: false,
      filaments: [aFilamentProfile(), aFilamentProfile({ id: 2, name: "Workshop PETG" })],
    });
    const choice = await screen.findByRole("button", { name: /^Workshop PETG/ });
    choice.focus();
    await user.keyboard("{Enter}");
    expect(choice).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("region", { name: "Settings for Workshop PETG" })).toBeVisible();
    expect(
      screen.queryByRole("textbox", { name: "Filament preset name 2" }),
    ).not.toBeInTheDocument();
    const edit = screen.getByRole("button", { name: "Edit preset Workshop PETG" });
    edit.focus();
    await user.keyboard("{Enter}");
    expect(screen.getByRole("textbox", { name: "Filament preset name 2" })).toBeVisible();
  });
  it("switches the full details to the selected preset", async () => {
    const user = userEvent.setup();
    await renderCard({
      expand: false,
      filaments: [aFilamentProfile(), aFilamentProfile({ id: 2, name: "Workshop PETG" })],
    });
    await user.click(await screen.findByRole("button", { name: /^Workshop PETG/ }));
    expect(
      screen.queryByRole("region", { name: "Settings for Everyday PLA" }),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Settings for Workshop PETG" })).toBeVisible();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  });
  it("preserves an invalid draft across profile selection", async () => {
    const app = await renderCard({
      filaments: [aFilamentProfile(), aFilamentProfile({ id: 2, name: "Workshop PETG" })],
    });
    fireEvent.change(screen.getByRole("textbox", { name: "Filament cost per kg 1" }), {
      target: { value: "-1" },
    });
    await closeProfileEditor();
    await userEvent.click(screen.getByRole("button", { name: /^Workshop PETG/ }));
    await userEvent.click(screen.getByRole("button", { name: /^Everyday PLA/ }));
    await userEvent.click(screen.getByRole("button", { name: "Edit preset Everyday PLA" }));
    expect(screen.getByRole("textbox", { name: "Filament cost per kg 1" })).toHaveValue("-1");
    expect(screen.getByText("Cost must be 0 or more.")).toBeVisible();
    expect(app.requestsWithMethod("PATCH")).toHaveLength(0);
  });
  it.each(["19,95", "19.95"])("saves filament cost %s when closing the editor", async (input) => {
    const app = await renderCard({
      routes: {
        "PATCH /api/v1/filament-profiles/1": json(aFilamentProfile({ cost_per_kg: 19.95 })),
      },
    });
    fireEvent.change(screen.getByRole("textbox", { name: "Filament cost per kg 1" }), {
      target: { value: input },
    });
    await closeProfileEditor();
    await waitFor(() => expect(app.requestsWithMethod("PATCH")).toHaveLength(1));
    expect(JSON.parse(app.requestsWithMethod("PATCH")[0].body)).toEqual({ cost_per_kg: 19.95 });
  });
  it("shows long notes in a multiline control", async () => {
    const notes = "A long calibration note. ".repeat(12);
    await renderCard({ filaments: [aFilamentProfile({ notes })] });
    expect(screen.getByRole("textbox", { name: "Filament notes 1" }).tagName).toBe("TEXTAREA");
    expect(screen.getByRole("textbox", { name: "Filament notes 1" })).toHaveValue(notes);
  });
});

describe("Profile consultation and editing", () => {
  it("opens a linked printer profile from its URL", async () => {
    await renderCard({
      at: "/profiles?tab=printers&profile=2",
      expand: false,
      printers: [aPrinterProfile(), aPrinterProfile({ id: 2, name: "Bambu P1S" })],
    });
    const details = await screen.findByRole("complementary");
    expect(within(details).getByRole("heading", { name: "Bambu P1S" })).toBeVisible();
    expect(within(details).getByText("Cost not configured")).toBeVisible();
  });

  it("shows the configured machine rate in the selected profile", async () => {
    await renderCard({
      expand: false,
      at: "/profiles?tab=printers",
      printers: [
        aPrinterProfile({
          expenses: {
            acquisition_cost: 500,
            lifetime_hours: 1000,
            lifetime_maintenance: 100,
            power_watts: 200,
            electricity_per_kwh: 0.25,
            extra_per_hour: 1,
            failure_rate_percent: 0,
          },
        }),
      ],
    });
    const details = await screen.findByRole("complementary");
    expect(within(details).getByText("Machine cost per print hour")).toBeVisible();
    expect(within(details).getByText(/1\.65/)).toBeVisible();
    const electricity = within(details).getByText("Electricity").parentElement;
    expect(electricity).toHaveTextContent("0.05");
  });

  it("isolates selection by preset kind", async () => {
    await renderCard({ expand: false });
    await userEvent.click(screen.getByRole("tab", { name: /Printers/ }));
    expect(screen.getByRole("button", { name: /^Voron 2\.4/ })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Edit preset Voron 2.4 — 0.4 mm" })).toBeVisible();
    await userEvent.click(screen.getByRole("tab", { name: /Filaments/ }));
    expect(screen.getByRole("button", { name: /^Everyday PLA/ })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  });
  it.each(["filament", "printer"] as const)(
    "opens %s settings without editable fields or writes",
    async (kind) => {
      const app = await renderCard({
        expand: false,
        filaments: [aFilamentProfile({ notes: "Calibration notes" })],
        printers: [aPrinterProfile({ notes: "Calibration notes" })],
      });
      if (kind === "printer") await userEvent.click(screen.getByRole("tab", { name: /Printers/ }));
      expect(await screen.findByText("Calibration notes")).toBeVisible();
      expect(screen.getByRole("button", { name: /^Edit preset / })).toBeVisible();
      expect(screen.getByRole("button", { name: /^Delete .* preset / })).toBeVisible();
      expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
      expect(app.requestsWithMethod("PATCH")).toHaveLength(0);
      expect(app.requestsWithMethod("DELETE")).toHaveLength(0);
    },
  );
  it("retains an invalid draft across editor toggles", async () => {
    const app = await renderCard();
    fireEvent.change(screen.getByRole("textbox", { name: "Filament cost per kg 1" }), {
      target: { value: "-1" },
    });
    await closeProfileEditor();
    expect(
      screen.queryByRole("textbox", { name: "Filament cost per kg 1" }),
    ).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Edit preset Everyday PLA" }));
    expect(screen.getByRole("textbox", { name: "Filament cost per kg 1" })).toHaveValue("-1");
    expect(screen.getByText("Cost must be 0 or more.")).toBeVisible();
    expect(app.requestsWithMethod("PATCH")).toHaveLength(0);
  });
  it("saves a changed value when returning from the editor to consultation", async () => {
    const app = await renderCard({
      routes: { "PATCH /api/v1/filament-profiles/1": json(aFilamentProfile({ cost_per_kg: 42 })) },
    });
    fireEvent.change(screen.getByRole("textbox", { name: "Filament cost per kg 1" }), {
      target: { value: "42" },
    });
    await closeProfileEditor();
    await waitFor(() => expect(app.requestsWithMethod("PATCH")).toHaveLength(1));
    expect(JSON.parse(app.requestsWithMethod("PATCH")[0].body)).toEqual({ cost_per_kg: 42 });
    expect(
      screen.queryByRole("textbox", { name: "Filament cost per kg 1" }),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Settings for Everyday PLA" })).toBeVisible();
  });
});
