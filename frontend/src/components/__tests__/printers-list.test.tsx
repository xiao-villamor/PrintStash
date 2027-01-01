/*
 * Adding a printer, which is where providers' credential sets collide in
 * one form.
 *
 * One `Printer` row carries the fields for every provider, so the form is a set
 * of branches over one shape — and the failure mode is *mixing*: submitting
 * PrusaLink digest credentials alongside an empty Moonraker URL, or an Elegoo
 * Neptune 4 as its own provider rather than as a Moonraker variant. Every one of
 * those inserts happily and produces a printer that cannot connect, with an error
 * that names a transport rather than a wrong field.
 *
 * The double-submit case is separate and worth its own test: adding a printer is
 * not idempotent, so a second click before the request resolves creates two.
 *
 * The card half is about the display *preference* being honoured while a page is
 * already mounted. A preference read only at mount means the user toggles printer
 * artwork in settings, comes back, and nothing changed until a reload.
 *
 * Model detection has three outcomes and all three are here, because the fallback
 * is the one users hit: a printer whose model we cannot detect must still be
 * nameable, or the fleet view shows an unlabelled machine forever.
 */

import {
  aCrealityPrinter,
  aDuetPrinter,
  aFlashforgePrinter,
  aRaise3DPrinter,
  aPrintJob,
  aPrinterDiscovery,
  anUltiMakerPrinter,
  anEditingBase,
  printerAccess,
} from "@/test-support/factories";
import "@testing-library/jest-dom/vitest";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useLocation } from "@tanstack/react-router";
import { SHARED_PRINTER_CONTRACT } from "@/generated/printer-contracts";
import { printerArtwork } from "@/lib/orca-printer-images";
import { TestRouter } from "@/test-support/router";

import { PrintersPage } from "@/components/printers-list";
import { writePrinterCardImagePreference } from "@/lib/printer-card-display";
import { AuthContext, type AuthState } from "@/lib/auth-context";
import { cameraKeys } from "@/features/printers/cameras/queries";
import { queryKeys } from "@/lib/query-client";
import { I18nProvider } from "@/lib/i18n";
import type { BindingRead } from "@/lib/api/energy";
import type {
  FleetSpoolLevels,
  FleetSummary,
  PrintJobRead,
  PrinterCreate,
  PrinterRead,
  PrinterUpdate,
} from "@/types";

/**
 * The page runs against its real collaborators here: the real query hooks over
 * a pre-seeded cache, the real api client, the real auth context and router.
 * Only `fetch` is stood in for, which is what lets these tests pin the exact
 * HTTP request each setup form produces — the contract the backend router reads.
 */

const fetchMock = vi.fn<typeof fetch>();

function printerResponse(printer: PrinterRead): Response {
  return new Response(JSON.stringify(printer), {
    status: 200,
    headers: { "content-type": "application/json" },
  });
}

/** Requests the api client sent with the given verb, oldest first. */
function requestsWithMethod(method: string) {
  return fetchMock.mock.calls
    .filter(([, init]) => init?.method === method)
    .map(([input, init]) => ({ url: String(input), body: String(init?.body ?? "") }));
}

const EMPTY_FLEET_SUMMARY: FleetSummary = {
  total_printers: 0,
  queued_jobs: 0,
  active_jobs: 0,
  draining_printers: 0,
  maintenance_printers: 0,
  attention_jobs: 0,
  printers: [],
};

const ADMIN_AUTH: AuthState = {
  user: { id: 1, username: "admin", email: null, is_superuser: true },
  loading: false,
  login: vi.fn<AuthState["login"]>(),
  establishVerifiedSession: () => {},
  logout: vi.fn<AuthState["logout"]>(),
  refresh: vi.fn<AuthState["refresh"]>(),
};
const MEMBER_AUTH: AuthState = {
  ...ADMIN_AUTH,
  user: { id: 2, username: "member", email: null, is_superuser: false },
};

/** FleetQueuePanel's history window is part of its query key. */
const FLEET_QUEUE_HISTORY_LIMIT = 20;

function renderPrintersPage(
  seed: {
    printers?: PrinterRead[];
    summary?: FleetSummary;
    jobs?: PrintJobRead[];
    auth?: AuthState;
    printersFailed?: boolean;
    spoolLevels?: FleetSpoolLevels;
    path?: string;
  } = {},
) {
  const client = new QueryClient({
    defaultOptions: {
      // Seeded data must stay put: nothing here may fall back to the network.
      queries: {
        retry: false,
        retryOnMount: false,
        staleTime: Infinity,
        refetchOnWindowFocus: false,
      },
    },
  });
  if (seed.printersFailed) {
    client
      .getQueryCache()
      .build(client, { queryKey: queryKeys.printers })
      .setState({ status: "error", error: new Error("boom"), data: undefined });
  } else {
    client.setQueryData(queryKeys.printers, seed.printers ?? []);
  }
  client.setQueryData([...queryKeys.fleetQueue, FLEET_QUEUE_HISTORY_LIMIT], seed.jobs ?? []);
  client.setQueryData(cameraKeys.fleet, []);
  client.setQueryData(["printer-discovery"], aPrinterDiscovery({ network_mode: "off" }));
  client.setQueryData(queryKeys.fleetSummary, seed.summary ?? EMPTY_FLEET_SUMMARY);
  client.setQueryData(
    queryKeys.fleetSpoolLevels,
    seed.spoolLevels ?? { status: "available", read_at: null, levels: [] },
  );

  return render(
    <TestRouter initialEntries={[seed.path ?? "/printers"]}>
      <QueryClientProvider client={client}>
        <I18nProvider>
          <AuthContext.Provider value={seed.auth ?? ADMIN_AUTH}>
            <PrintersPage />
            <LocationProbe />
          </AuthContext.Provider>
        </I18nProvider>
      </QueryClientProvider>
    </TestRouter>,
  );
}

/** Exposes the router's search string, which a reload restores the page from. */
function LocationProbe() {
  const search = useLocation({ select: (location) => location.searchStr });
  return <output data-testid="location-search">{search}</output>;
}

function fleetCard(name: string) {
  const card = screen.getByRole("link", { name }).closest("article");
  if (!card) throw new Error(`No fleet card for ${name}`);
  return card;
}

/** Opens a printer card's context menu, as a right click does. */
function openCardMenu(name: string) {
  fireEvent.contextMenu(fleetCard(name));
}

async function chooseCardAction(name: string, action: string) {
  openCardMenu(name);
  await userEvent.click(await screen.findByRole("menuitem", { name: action }));
}

function makePrinter(overrides: Partial<PrinterRead> = {}): PrinterRead {
  return {
    ...anEditingBase(),
    provider_material_sync_enabled: true,
    operator_release_required: false,
    id: 1,
    name: "Voron 2.4",
    provider: "moonraker",
    moonraker_url: "http://10.0.0.1:7125",
    has_bambu_access_code: false,
    has_prusalink_password: false,
    has_prusalink_api_key: false,
    has_elegoo_centauri_access_code: false,
    has_octoprint_api_key: false,
    has_duet_password: false,
    has_raise3d_password: false,
    has_flashforge_check_code: false,
    has_api_key: false,
    access: { role: "admin", can_view: true, can_print: true, can_control: true, can_admin: true },
    capabilities: {
      can_start: true,
      can_pause: true,
      can_resume: true,
      can_cancel: true,
      can_live_status: true,
      can_upload: true,
      can_list_files: true,
      can_send_gcode: true,
      can_measure_consumption: true,
      can_import_history: true,
      controls: [],
      accepted_print_formats: ["gcode_text"],
      support_notes: [],
      unsupported_actions: [],
    },
    notes: null,
    group: null,
    is_default: false,
    drain_mode: false,
    drain_reason: null,
    drain_updated_at: null,
    status: "ready",
    last_seen_at: null,
    last_error: null,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    ...overrides,
  };
}

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
  fetchMock.mockReset();
  fetchMock.mockImplementation((input, init) => {
    if (!init?.method || init.method === "GET") {
      const url = String(input);
      const body = url.includes("/fleet/summary")
        ? EMPTY_FLEET_SUMMARY
        : url.includes("/energy-binding")
          ? null
          : url.includes("/printer-discovery")
            ? aPrinterDiscovery({ network_mode: "off" })
            : url.includes("/energy/connections")
              ? { items: [], next_cursor: null }
              : [makePrinter()];
      return Promise.resolve(
        new Response(JSON.stringify(body), {
          status: 200,
          headers: { "content-type": "application/json" },
        }),
      );
    }
    return Promise.resolve(printerResponse(makePrinter()));
  });

  window.localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

const OUTLET_BINDING = {
  id: 7,
  connection_id: 4,
  physical_id: "shelly-voron",
  energy_entity: null,
  power_entity: "switch:0",
  cadence_s: 30,
  publication_s: 30,
  max_power_w: 3600,
  derived: true,
  started_at: "2026-12-01T10:00:00Z",
  health: "connected",
  last_success: null,
  error_code: null,
} satisfies BindingRead;

async function openForm() {
  renderPrintersPage();
  await userEvent.click(screen.getByRole("button", { name: /add printer/i }));
}

describe("PrinterSetupForm", () => {
  it("names the Add printer dialog", async () => {
    await openForm();
    expect(screen.getByRole("dialog", { name: "Add printer" })).toBeVisible();
  });

  it("suggests an IP address for the printer", async () => {
    await openForm();
    expect(screen.getByLabelText("Moonraker URL")).toHaveAttribute(
      "placeholder",
      "http://192.168.1.50:7125",
    );
  });

  it("rejects an address that is only a scheme instead of saving it", async () => {
    await openForm();
    const dialog = screen.getByRole("dialog", { name: "Add printer" });
    await userEvent.type(within(dialog).getByLabelText("Printer name"), "Ender");
    await userEvent.type(screen.getByLabelText("Moonraker URL"), "://");

    await userEvent.click(within(dialog).getByRole("button", { name: "Add printer" }));

    expect(
      await within(dialog).findByText("Enter an address like http://192.168.1.20:7125"),
    ).toBeVisible();
    expect(screen.getByLabelText("Moonraker URL")).toHaveAttribute("aria-invalid", "true");
  });

  it("explains that .local names may not resolve from the container", async () => {
    await openForm();
    expect(screen.getByLabelText("Moonraker URL")).toHaveAccessibleDescription(
      "Use the printer's IP address. A name ending in .local works only when PrintStash runs directly on your network.",
    );
  });

  it("submits only once when add is triggered twice before request resolves", async () => {
    let resolveCreate!: () => void;
    fetchMock.mockImplementation((input, init) =>
      init?.method === "POST"
        ? new Promise<Response>((resolve) => {
            resolveCreate = () => resolve(printerResponse(makePrinter()));
          })
        : Promise.resolve(
            new Response(
              JSON.stringify(
                String(input).includes("/fleet/summary") ? EMPTY_FLEET_SUMMARY : [makePrinter()],
              ),
              { status: 200, headers: { "content-type": "application/json" } },
            ),
          ),
    );
    await openForm();
    await userEvent.type(screen.getByLabelText("Printer name"), "Voron");
    await userEvent.type(screen.getByLabelText("Moonraker URL"), "http://voron.local:7125");
    const form = screen.getByLabelText("Printer name").closest("form")!;

    form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));

    expect(requestsWithMethod("POST")).toHaveLength(1);
    resolveCreate();
    await waitFor(() => expect(screen.queryByText("Adding...")).not.toBeInTheDocument());
  });

  it.each([
    {
      brand: "Flashforge",
      models: ["Adventurer 5M", "Adventurer 5M Pro", "AD5X", "Creator 5", "Creator 5 Pro"],
    },
    { brand: "Creality", models: ["K1", "K1 Max", "K1C"] },
    { brand: "Sovol", models: ["SV08", "SV08 MAX", "SV06 ACE", "SV06 Plus ACE", "Zero"] },
    {
      brand: "RatRig",
      models: ["V-Core 3", "V-Core 4", "V-Core 4 Hybrid", "V-Core 4 IDEX", "V-Minion"],
    },
    { brand: "Snapmaker", models: ["U1"] },
    { brand: "UltiMaker", models: ["S5"] },
    { brand: "Voron", models: ["0", "2.4", "Trident", "Switchwire"] },
  ])("offers the supported $brand models", async ({ brand, models }) => {
    await openForm();
    await userEvent.click(screen.getByRole("button", { name: "Choose printer model" }));

    const group = within(screen.getByRole("region", { name: brand }));
    expect(group.getAllByRole("button").map((button) => button.textContent)).toEqual(
      expect.arrayContaining(models.map((model) => `${brand} ${model}`)),
    );
  });

  async function openSetup(kind: string) {
    await openForm();
    const dialog = within(screen.getByRole("dialog", { name: "Add printer" }));
    fireEvent.input(dialog.getByLabelText("Printer name"), { target: { value: "Workshop" } });
    await userEvent.selectOptions(dialog.getByLabelText("Integration"), kind);
    return dialog;
  }

  it.each([
    { answer: "as offered", clicks: 0, required: true },
    { answer: "turned off", clicks: 1, required: false },
  ])("saves whether the queue waits for the part, $answer", async ({ clicks, required }) => {
    const dialog = await openSetup("moonraker");
    const question = dialog.getByRole("checkbox", {
      name: "Wait until someone removes the part before the next print",
    });
    fireEvent.input(dialog.getByLabelText("Moonraker URL"), {
      target: { value: "http://192.168.1.50:7125" },
    });

    for (let click = 0; click < clicks; click += 1) await userEvent.click(question);
    await userEvent.click(dialog.getByRole("button", { name: "Add printer" }));

    await waitFor(() => expect(requestsWithMethod("POST")).toHaveLength(1));
    expect(JSON.parse(requestsWithMethod("POST")[0]!.body)).toMatchObject({
      operator_release_required: required,
    });
  });

  it("leaves the part question out for a printer it only watches", async () => {
    const dialog = await openSetup("ultimaker");

    expect(dialog.queryByRole("checkbox", { name: /removes the part/ })).toBeNull();
  });

  it("adds UltiMaker without carrying over the Raise3D password", async () => {
    const dialog = await openSetup("raise3d");
    fireEvent.input(dialog.getByLabelText("Raise3D password"), { target: { value: "unused" } });
    await userEvent.selectOptions(dialog.getByLabelText("Integration"), "ultimaker");
    const address = dialog.getByLabelText("UltiMaker URL");
    expect(dialog.getByText("Local monitoring for UltiMaker 3, 3 Extended and S5.")).toBeVisible();
    expect(address).toHaveAttribute("placeholder", "http://192.168.1.50");
    expect(dialog.queryByLabelText(/password|key|code|serial/i)).toBeNull();

    fireEvent.input(address, { target: { value: " http://192.168.1.50 " } });
    await userEvent.click(dialog.getByRole("button", { name: "Add printer" }));

    await waitFor(() => expect(requestsWithMethod("POST")).toHaveLength(1));
    expect(JSON.parse(requestsWithMethod("POST")[0]!.body)).toEqual({
      name: "Workshop",
      provider: "ultimaker",
      ultimaker_url: "http://192.168.1.50",
    });
  });

  it("adds Raise3D with only its developer API credentials", async () => {
    const dialog = await openSetup("raise3d");
    const address = dialog.getByLabelText("Raise3D URL");
    const password = dialog.getByLabelText("Raise3D password");
    expect(
      dialog.getByText("Local monitoring for Pro2 with the RaiseTouch developer API enabled."),
    ).toBeVisible();
    expect(address).toHaveAttribute("placeholder", "http://192.168.1.50:10800");
    expect(password).toHaveAttribute("type", "password");
    expect(password).toBeRequired();

    fireEvent.input(address, { target: { value: " https://printer:10800 " } });
    fireEvent.input(password, { target: { value: " test-password " } });
    await userEvent.click(dialog.getByRole("button", { name: "Add printer" }));

    await waitFor(() => expect(requestsWithMethod("POST")).toHaveLength(1));
    expect(JSON.parse(requestsWithMethod("POST")[0]!.body)).toEqual({
      name: "Workshop",
      provider: "raise3d",
      raise3d_url: "https://printer:10800",
      raise3d_password: " test-password ",
    });
  });

  it("adds Creality LAN without credentials", async () => {
    const dialog = await openSetup("duet");
    await userEvent.type(dialog.getByLabelText(/Duet password/), "unused");
    await userEvent.selectOptions(dialog.getByLabelText("Integration"), "creality_lan");
    const address = dialog.getByLabelText("Creality URL");
    expect(address).toHaveAttribute("placeholder", "ws://192.168.1.50:9999");
    expect(dialog.queryByLabelText(/password|key|code|serial/i)).toBeNull();

    await userEvent.type(address, " ws://192.168.1.50:9999 ");
    await userEvent.click(dialog.getByRole("button", { name: "Add printer" }));

    await waitFor(() => expect(requestsWithMethod("POST")).toHaveLength(1));
    expect(JSON.parse(requestsWithMethod("POST")[0]!.body)).toEqual({
      name: "Workshop",
      provider: "creality_lan",
      creality_url: "ws://192.168.1.50:9999",
    });
  });

  it.each([
    {
      label: "a password",
      password: " test-password ",
      fields: { duet_password: " test-password " },
    },
    { label: "no password", password: "", fields: {} },
  ])("adds Duet with $label", async ({ password, fields }) => {
    const dialog = await openSetup("duet");
    const secret = dialog.getByLabelText(/Duet password/);
    expect(secret).toHaveAttribute("type", "password");
    expect(secret).not.toBeRequired();

    fireEvent.input(secret, { target: { value: password } });
    await userEvent.type(dialog.getByLabelText("Duet URL"), "https://duet.local");
    await userEvent.click(dialog.getByRole("button", { name: "Add printer" }));

    await waitFor(() => expect(requestsWithMethod("POST")).toHaveLength(1));
    expect(JSON.parse(requestsWithMethod("POST")[0]!.body)).toEqual({
      name: "Workshop",
      provider: "duet",
      duet_url: "https://duet.local",
      ...fields,
    });
  });

  it.each([
    { label: "missing", value: "", kind: "raise3d", brand: "Raise3D" },
    { label: "spaces", value: "   ", kind: "raise3d", brand: "Raise3D" },
    { label: "control character", value: "test\tsecret", kind: "raise3d", brand: "Raise3D" },
    { label: "over limit", value: "a".repeat(256), kind: "raise3d", brand: "Raise3D" },
    { label: "spaces", value: "   ", kind: "duet", brand: "Duet" },
    { label: "control character", value: "test\tsecret", kind: "duet", brand: "Duet" },
    { label: "over limit", value: "a".repeat(256), kind: "duet", brand: "Duet" },
  ])("rejects an invalid $brand password on creation ($label)", async ({ value, kind, brand }) => {
    const dialog = await openSetup(kind);
    const password = dialog.getByLabelText(/password/i);
    fireEvent.input(dialog.getByLabelText(brand + " URL"), { target: { value: "http://printer" } });

    fireEvent.input(password, { target: { value } });
    await userEvent.click(dialog.getByRole("button", { name: "Add printer" }));

    expect(password).toHaveFocus();
    expect(password).toHaveAttribute("aria-invalid", "true");
    expect(requestsWithMethod("POST")).toHaveLength(0);
  });

  it("clears monitoring validation on switching integration", async () => {
    const dialog = await openSetup("duet");
    fireEvent.input(dialog.getByLabelText("Duet URL"), {
      target: { value: "http://printer/status" },
    });
    await userEvent.click(dialog.getByRole("button", { name: "Add printer" }));
    expect(dialog.getByRole("alert")).toHaveTextContent("http://192.168.1.50");

    await userEvent.selectOptions(dialog.getByLabelText("Integration"), "creality_lan");

    expect(dialog.getByLabelText("Creality URL")).toHaveValue("");
    expect(dialog.queryByRole("alert")).toBeNull();
  });

  it.each([
    { kind: "creality_lan", label: "Creality URL", value: "" },
    { kind: "creality_lan", label: "Creality URL", value: "ws://printer" },
    { kind: "ultimaker", label: "UltiMaker URL", value: "" },
    { kind: "ultimaker", label: "UltiMaker URL", value: "http://printer/api" },
    { kind: "raise3d", label: "Raise3D URL", value: "" },
    { kind: "raise3d", label: "Raise3D URL", value: "ws://printer:10800" },
    { kind: "duet", label: "Duet URL", value: "" },
    { kind: "duet", label: "Duet URL", value: "http://duet.local/status" },
  ])("requires a valid $label for '$value'", async ({ kind, label, value }) => {
    const dialog = await openSetup(kind);
    const address = dialog.getByLabelText(label);

    fireEvent.input(address, { target: { value } });
    await userEvent.click(dialog.getByRole("button", { name: "Add printer" }));

    expect(address).toHaveFocus();
    expect(address).toHaveAttribute("aria-invalid", "true");
    expect(requestsWithMethod("POST")).toHaveLength(0);
  });

  it.each(
    SHARED_PRINTER_CONTRACT.setupOptions.filter(
      (option) =>
        option.provider === "moonraker" && option.variant && option.variant !== "elegoo_neptune4",
    ),
  )("submits $value through Moonraker", async ({ value, variant }) => {
    const dialog = await openSetup(value);
    const key = dialog.getByLabelText(/Moonraker API key/);
    expect(key).not.toBeRequired();

    fireEvent.input(dialog.getByLabelText("Moonraker URL"), {
      target: { value: "http://printer:7125" },
    });
    fireEvent.input(key, { target: { value: "test-key" } });
    await userEvent.click(dialog.getByRole("button", { name: "Add printer" }));

    await waitFor(() => expect(requestsWithMethod("POST")).toHaveLength(1));
    expect(JSON.parse(requestsWithMethod("POST")[0]!.body)).toEqual({
      operator_release_required: true,
      name: "Workshop",
      provider: "moonraker",
      provider_variant: variant,
      moonraker_url: "http://printer:7125",
      api_key: "test-key",
    });
  });

  it("preserves a manual model across preset changes", async () => {
    const dialog = await openSetup("sovol_sv08");
    await userEvent.click(dialog.getByRole("button", { name: "Choose printer model" }));
    await userEvent.click(screen.getByRole("button", { name: "RatRig V-Core 4 IDEX" }));

    await userEvent.selectOptions(await screen.findByLabelText("Integration"), "ratrig_ratos");
    await userEvent.type(screen.getByLabelText("Moonraker URL"), "http://printer:7125");
    await userEvent.click(
      within(screen.getByRole("dialog", { name: "Add printer" })).getByRole("button", {
        name: "Add printer",
      }),
    );

    await waitFor(() => expect(requestsWithMethod("POST")).toHaveLength(1));
    expect(JSON.parse(requestsWithMethod("POST")[0]!.body)).toEqual({
      operator_release_required: true,
      name: "Workshop",
      provider: "moonraker",
      provider_variant: "ratrig_ratos",
      model_name: "RatRig V-Core 4 IDEX",
      moonraker_url: "http://printer:7125",
    });
  });

  async function openFlashforgeForm() {
    await openForm();
    await userEvent.type(screen.getByLabelText("Printer name"), "AD5X");
    await userEvent.selectOptions(screen.getByLabelText("Integration"), "flashforge");
    const dialog = within(screen.getByRole("dialog", { name: "Add printer" }));
    return {
      address: dialog.getByLabelText("Flashforge URL"),
      serial: dialog.getByLabelText("Printer serial"),
      code: dialog.getByLabelText("Check code"),
      add: dialog.getByRole("button", { name: "Add printer" }),
    };
  }

  it("clears pairing credentials when changing integrations", async () => {
    const { serial, code } = await openFlashforgeForm();
    const integrations = screen.getByLabelText("Integration");
    fireEvent.input(serial, { target: { value: "TEST-AD5X" } });
    fireEvent.input(code, { target: { value: "example-code" } });
    await userEvent.selectOptions(integrations, "duet");
    fireEvent.input(screen.getByLabelText(/Duet password/), { target: { value: "test-password" } });
    await userEvent.selectOptions(integrations, "raise3d");
    expect(screen.getByLabelText("Raise3D password")).toHaveValue("");
    fireEvent.input(screen.getByLabelText("Raise3D password"), { target: { value: "test-raise" } });
    await userEvent.selectOptions(integrations, "flashforge");
    expect(screen.getByLabelText("Printer serial")).toHaveValue("");
    expect(screen.getByLabelText("Check code")).toHaveValue("");
    await userEvent.selectOptions(integrations, "duet");
    expect(screen.getByLabelText(/Duet password/)).toHaveValue("");
    await userEvent.selectOptions(integrations, "raise3d");
    expect(screen.getByLabelText("Raise3D password")).toHaveValue("");
  });

  it("clears Flashforge validation on switching integration", async () => {
    const { address, serial, code, add } = await openFlashforgeForm();
    fireEvent.input(address, { target: { value: "printer" } });
    fireEvent.input(serial, { target: { value: "TEST-AD5X" } });
    fireEvent.input(code, { target: { value: "12345678" } });
    await userEvent.click(add);
    expect(address).toHaveAttribute("aria-invalid", "true");
    await userEvent.selectOptions(screen.getByLabelText("Integration"), "moonraker");
    expect(screen.queryByRole("alert")).toBeNull();
    const url = screen.getByLabelText("Moonraker URL");
    expect(url).not.toHaveAttribute("aria-invalid", "true");
    await userEvent.type(url, "http://printer:7125");
    await userEvent.click(add);
    expect(JSON.parse(requestsWithMethod("POST")[0]!.body)).toEqual({
      operator_release_required: true,
      name: "AD5X",
      provider: "moonraker",
      moonraker_url: "http://printer:7125",
    });
  });

  it("adds Flashforge with only its LAN credentials", async () => {
    await openForm();
    await userEvent.type(screen.getByLabelText(/Moonraker API key/), "unused");
    await userEvent.selectOptions(screen.getByLabelText("Integration"), "flashforge");
    const dialog = within(screen.getByRole("dialog", { name: "Add printer" }));
    expect(
      dialog.getByText(
        "Local monitoring for Adventurer 5M, 5M Pro, AD5X, Creator 5 and Creator 5 Pro.",
      ),
    ).toBeVisible();
    expect(dialog.getByText(/monitoring only/i)).toBeVisible();
    expect(dialog.getByLabelText("Check code")).toHaveAttribute("type", "password");
    await userEvent.type(dialog.getByLabelText("Printer name"), "AD5X");
    await userEvent.type(dialog.getByLabelText("Flashforge URL"), "http://192.168.1.50:8898");
    await userEvent.type(dialog.getByLabelText("Printer serial"), " TEST-AD5X ");
    await userEvent.type(dialog.getByLabelText("Check code"), "12345678");
    await userEvent.click(dialog.getByRole("button", { name: "Add printer" }));
    await waitFor(() => expect(requestsWithMethod("POST")).toHaveLength(1));
    expect(JSON.parse(requestsWithMethod("POST")[0]!.body)).toEqual({
      name: "AD5X",
      provider: "flashforge",
      flashforge_url: "http://192.168.1.50:8898",
      flashforge_serial: "TEST-AD5X",
      flashforge_check_code: "12345678",
    });
  });

  it.each([
    "192.168.1.50:8898",
    "http://:8898",
    "ftp://printer:8898",
    "http://printer:0",
    "http://printer:65536",
    "http://user:pass@printer:8898",
    "http://printer:8898/status",
    "http://printer:8898?key=1",
    "http://printer:8898#status",
  ])("rejects an invalid Flashforge URL %s", async (value) => {
    const { address, serial, code, add } = await openFlashforgeForm();
    fireEvent.input(address, { target: { value } });
    fireEvent.input(serial, { target: { value: "TEST-AD5X" } });
    fireEvent.input(code, { target: { value: "12345678" } });
    await userEvent.click(add);
    expect(address).toHaveFocus();
    expect(address).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByRole("alert")).toHaveTextContent("http://192.168.1.50:8898");
    expect(requestsWithMethod("POST")).toHaveLength(0);
  });

  it.each(["", "   "])("requires Flashforge credentials %j", async (value) => {
    const { address, serial, code, add } = await openFlashforgeForm();
    fireEvent.input(address, { target: { value: "http://192.168.1.50:8898" } });
    fireEvent.input(serial, { target: { value } });
    fireEvent.input(code, { target: { value } });
    await userEvent.click(add);
    expect(serial).toHaveAttribute("aria-invalid", "true");
    expect(code).toHaveAttribute("aria-invalid", "true");
    expect(requestsWithMethod("POST")).toHaveLength(0);
  });

  it("submits PrusaLink Digest credentials without mixing provider fields", async () => {
    await openForm();
    await userEvent.type(screen.getByLabelText("Printer name"), "Prusa MK4");
    await userEvent.selectOptions(screen.getByLabelText("Integration"), "prusalink");
    await userEvent.type(screen.getByLabelText("PrusaLink URL"), "http://mk4.local");
    await userEvent.type(screen.getByLabelText("Password"), "secret");
    await userEvent.click(screen.getAllByRole("button", { name: /^add printer$/i }).at(-1)!);

    await waitFor(() => expect(requestsWithMethod("POST")).toHaveLength(1));
    const posted = requestsWithMethod("POST")[0]!;
    expect(posted.url).toBe("/api/v1/printers");
    const payload: PrinterCreate = JSON.parse(posted.body);
    expect(payload).toMatchObject({
      name: "Prusa MK4",
      provider: "prusalink",
      prusalink_url: "http://mk4.local",
      prusalink_auth_mode: "digest",
      prusalink_username: "maker",
      prusalink_password: "secret",
    });
    expect(payload).not.toHaveProperty("moonraker_url");
  });

  it("maps Elegoo Neptune 4 setup to Moonraker variant", async () => {
    await openForm();
    await userEvent.type(screen.getByLabelText("Printer name"), "Neptune 4 Max");
    await userEvent.selectOptions(screen.getByLabelText("Integration"), "elegoo_neptune4");
    await userEvent.type(screen.getByLabelText("Printer URL"), "http://neptune.local:7125");
    await userEvent.click(screen.getAllByRole("button", { name: /^add printer$/i }).at(-1)!);

    await waitFor(() => expect(requestsWithMethod("POST")).toHaveLength(1));
    const payload: PrinterCreate = JSON.parse(requestsWithMethod("POST")[0]!.body);
    expect(payload).toMatchObject({
      provider: "moonraker",
      provider_variant: "elegoo_neptune4",
      moonraker_url: "http://neptune.local:7125",
    });
  });

  it("explains that Centauri Carbon commands need the Mainboard ID while idle", async () => {
    await openForm();
    await userEvent.selectOptions(screen.getByLabelText("Integration"), "elegoo_centauri_carbon");

    expect(screen.getByLabelText(/Mainboard ID/i)).toBeInTheDocument();
    expect(
      screen.getByText("Needed for reliable printer commands while idle, paused, or errored."),
    ).toBeInTheDocument();
  });

  it("submits Centauri Carbon 2 local MQTT credentials", async () => {
    await openForm();
    await userEvent.type(screen.getByLabelText("Printer name"), "Centauri Carbon 2");
    await userEvent.selectOptions(screen.getByLabelText("Integration"), "elegoo_centauri_carbon_2");
    expect(screen.getAllByText(/enable lan only/i)).toHaveLength(2);
    await userEvent.type(screen.getByLabelText("Printer host or IP"), "192.168.1.51");
    await userEvent.type(screen.getByLabelText("Printer access code"), "ABC123");
    await userEvent.click(screen.getAllByRole("button", { name: /^add printer$/i }).at(-1)!);

    await waitFor(() => expect(requestsWithMethod("POST")).toHaveLength(1));
    const payload: PrinterCreate = JSON.parse(requestsWithMethod("POST")[0]!.body);
    expect(payload).toMatchObject({
      provider: "elegoo_centauri",
      provider_variant: "elegoo_centauri_carbon_2",
      elegoo_centauri_host: "192.168.1.51",
      elegoo_centauri_access_code: "ABC123",
    });
  });

  it("submits OctoPrint URL and API key", async () => {
    await openForm();
    await userEvent.type(screen.getByLabelText("Printer name"), "OctoPi");
    await userEvent.selectOptions(screen.getByLabelText("Integration"), "octoprint");
    await userEvent.type(screen.getByLabelText("OctoPrint URL"), "http://octopi.local");
    await userEvent.type(screen.getByLabelText("API key"), "secret-key");
    await userEvent.click(screen.getAllByRole("button", { name: /^add printer$/i }).at(-1)!);

    const added = () =>
      requestsWithMethod("POST").filter(({ url }) => url.startsWith("/api/v1/printers"));
    await waitFor(() => expect(added()).toHaveLength(1));
    const payload: PrinterCreate = JSON.parse(added()[0]!.body);
    expect(payload).toMatchObject({
      provider: "octoprint",
      octoprint_url: "http://octopi.local",
      octoprint_api_key: "secret-key",
    });
  });
});

describe("The scope of the queue", () => {
  beforeAll(async () => {
    await import("@/components/fleet-add-job");
  });

  const farm = [
    makePrinter({ id: 1, name: "Sidewinder", group: "F31-A", status: "ready", is_default: true }),
    makePrinter({ id: 2, name: "P2S", group: "F31-B", status: "ready" }),
    makePrinter({ id: 3, name: "Anycubic", group: null, status: "ready" }),
  ];
  const jobs = farm.map((printer) =>
    aPrintJob({ id: printer.id, printer_id: printer.id, remote_filename: `${printer.name}.gcode` }),
  );
  const option = (label: string) => screen.getByRole<HTMLOptionElement>("option", { name: label });
  const queue = () => within(screen.getByRole("region", { name: "Queued print jobs" }));
  async function openFrom(group: string, auth?: AuthState) {
    renderPrintersPage({ printers: farm, jobs, auth });
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Group" }), group);
    await userEvent.click(screen.getByRole("tab", { name: "Queue" }));
  }
  async function addToQueue() {
    const [add] = screen.getAllByRole("button", { name: "Add to queue" });
    await userEvent.click(add);
    return within(await screen.findByRole("dialog", { name: "Add to queue" }));
  }

  it.each([
    ["F31-B", "P2S.gcode", "Anycubic.gcode"],
    ["Ungrouped", "Anycubic.gcode", "P2S.gcode"],
  ])("keeps the group %s chosen in Fleet", async (group, shown, hidden) => {
    await openFrom(group);

    expect(option(group).selected).toBe(true);
    expect(queue().getByText(shown)).toBeVisible();
    expect(queue().queryByText(hidden)).toBeNull();
  });

  it("sends an administrator's new print to the chosen group", async () => {
    await openFrom("F31-B");

    const dialog = await addToQueue();

    expect(dialog.getByRole("radio", { name: "Group" })).toBeChecked();
    expect(dialog.getByRole("button", { name: "Target group" })).toHaveTextContent("F31-B");
  });

  it("proposes a member a printer of the chosen group", async () => {
    await openFrom("F31-B", MEMBER_AUTH);

    const dialog = await addToQueue();

    expect(dialog.getByRole("button", { name: "Printer" })).toHaveTextContent("P2S");
  });

  it("leaves the printer open when none of the group takes prints", async () => {
    renderPrintersPage({
      printers: [
        farm[0],
        makePrinter({
          ...farm[1],
          access: printerAccess({
            role: "view",
            can_print: false,
            can_control: false,
            can_admin: false,
          }),
        }),
      ],
      path: "/printers?tab=queue&group=group:F31-B",
    });

    const dialog = await addToQueue();

    expect(dialog.getByRole("button", { name: "Printer" })).toHaveTextContent("Choose printer");
  });

  it("opens on the printer its address names", async () => {
    renderPrintersPage({ printers: farm, jobs, path: "/printers?tab=queue&printer=3" });

    expect(option("Anycubic").selected).toBe(true);
    expect(queue().getByText("Anycubic.gcode")).toBeVisible();
    expect(queue().queryByText("P2S.gcode")).toBeNull();
    const dialog = await addToQueue();
    expect(dialog.getByRole("button", { name: "Printer" })).toHaveTextContent("Anycubic");
  });

  it("writes a changed filter in the address", async () => {
    renderPrintersPage({ printers: farm, jobs, path: "/printers?tab=queue&printer=3" });

    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Printer" }), "P2S");
    expect(
      new URLSearchParams(screen.getByTestId("location-search").textContent).get("printer"),
    ).toBe("2");
    await userEvent.selectOptions(
      screen.getByRole("combobox", { name: "Printer" }),
      "All printers",
    );

    expect(screen.getByTestId("location-search")).toHaveTextContent("?tab=queue");
    expect(queue().getByText("Sidewinder.gcode")).toBeVisible();
  });
});

describe("PrinterCard", () => {
  it("switches to global queue empty state", async () => {
    renderPrintersPage();
    await userEvent.click(screen.getByRole("tab", { name: "Queue" }));
    const queue = within(screen.getByRole("region", { name: "Queued print jobs" }));
    expect(queue.getByText("The queue is empty")).toBeVisible();
    expect(queue.getByRole("button", { name: "Add to queue" })).toBeEnabled();
  });

  it("summarizes fleet health and filters by printer group", async () => {
    renderPrintersPage({
      printers: [
        makePrinter({ id: 1, name: "Workshop Voron", group: "Workshop", status: "printing" }),
        makePrinter({ id: 2, name: "Garage Prusa", group: "Garage", status: "offline" }),
      ],
      summary: { ...EMPTY_FLEET_SUMMARY, total_printers: 2, active_jobs: 1 },
    });

    expect(screen.getByLabelText("Fleet summary")).toHaveTextContent("1");
    // DOM implementations differ on whether adjacent text nodes insert a space.
    await userEvent.selectOptions(
      screen.getByRole("combobox", { name: "Group" }),
      screen.getByRole("option", { name: "Workshop" }),
    );
    expect(screen.getByRole("link", { name: "Workshop Voron" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Garage Prusa" })).not.toBeInTheDocument();
  });

  it("groups the printers that match the fleet health filter", async () => {
    renderPrintersPage({
      printers: [
        makePrinter({ id: 1, name: "Lab Voron", group: "Lab", status: "error" }),
        makePrinter({ id: 2, name: "Workshop Prusa", group: "Workshop", status: "ready" }),
        makePrinter({ id: 3, name: "Standalone printer", group: " ", status: "offline" }),
      ],
    });

    await userEvent.click(screen.getByRole("button", { name: "Group printers" }));
    expect(
      within(screen.getByRole("region", { name: "Ungrouped" })).getByRole("link", {
        name: "Standalone printer",
      }),
    ).toBeVisible();

    await userEvent.click(screen.getByRole("button", { name: /Needs attention/ }));
    expect(
      within(screen.getByRole("region", { name: "Lab" })).getByRole("link", {
        name: "Lab Voron",
      }),
    ).toBeVisible();
    expect(screen.queryByRole("region", { name: "Workshop" })).not.toBeInTheDocument();
  });

  it("presents the scoped fleet workload in each printer card", () => {
    renderPrintersPage({
      printers: [makePrinter({ id: 1, status: "printing" })],
      summary: {
        ...EMPTY_FLEET_SUMMARY,
        active_jobs: 1,
        queued_jobs: 1,
        printers: [
          {
            printer_id: 1,
            name: "Voron 2.4",
            group: null,
            status: "printing",
            current_job_id: 12,
            current_job_name: "current.gcode",
            current_priority: "normal",
            progress: 0.42,
            next_job_id: 14,
            next_job_name: "next.gcode",
            next_priority: "normal",
            drain_mode: false,
            maintenance: false,
            pending_operator_release: true,
            failure_suspected: false,
            loaded_slots: ["AMS 0 tray 0 · PLA · #D42C2C"],
            loaded_material_slots: [
              {
                slot_key: "ams0-tray0",
                label: "AMS 0 tray 0 · front",
                material_type: "PLA",
                material_brand: null,
                spool_filament_id: null,
                color_hex: "#D42C2C",
                spool_id: null,
                spool_name: null,
              },
            ],
            nozzle_diameter_mm: 0.4,
          },
        ],
      },
    });

    expect(screen.getByText("current.gcode")).toBeVisible();
    expect(screen.getByText("42%")).toBeVisible();
    expect(screen.getByText("next.gcode")).toBeVisible();
    expect(screen.getByText("Remove the finished part")).toBeVisible();
    expect(screen.getByText("PLA")).toBeVisible();
    const feeds = screen.getByRole("region", { name: "Filaments" });
    expect(within(feeds).getByRole("button", { name: /AMS 0 tray 0 · front/ })).toBeVisible();
    expect(screen.queryByText(/#D42C2C/)).not.toBeInTheDocument();
    expect(screen.queryByText("Fan")).not.toBeInTheDocument();
  });

  function cardRow(
    extra: Partial<FleetSummary["printers"][number]>,
  ): FleetSummary["printers"][number] {
    return {
      printer_id: 1,
      name: "Bambu",
      group: null,
      status: "ready",
      current_job_id: null,
      current_job_name: null,
      current_priority: null,
      progress: null,
      next_job_id: null,
      next_job_name: null,
      next_priority: null,
      drain_mode: false,
      maintenance: false,
      pending_operator_release: false,
      failure_suspected: false,
      loaded_slots: [],
      nozzle_diameter_mm: null,
      ...extra,
    };
  }

  it("filters the fleet to a print that may be failing", async () => {
    renderPrintersPage({
      printers: [
        makePrinter({ id: 1, name: "Failing", status: "printing" }),
        makePrinter({ id: 2, name: "Fine", status: "printing" }),
      ],
      summary: {
        ...EMPTY_FLEET_SUMMARY,
        printers: [
          cardRow({ printer_id: 1, status: "printing", failure_suspected: true }),
          cardRow({ printer_id: 2, status: "printing" }),
        ],
      },
    });

    await userEvent.click(screen.getByRole("button", { name: /Needs attention/ }));

    expect(screen.getByRole("link", { name: "Failing" })).toBeVisible();
    expect(screen.getByText("This print may be failing")).toBeVisible();
    expect(screen.queryByRole("link", { name: "Fine" })).not.toBeInTheDocument();
  });

  it("tells when the running print ends", async () => {
    renderPrintersPage({
      printers: [makePrinter({ id: 1, status: "printing" })],
      summary: {
        ...EMPTY_FLEET_SUMMARY,
        printers: [cardRow({ status: "printing", current_job_id: 7, remaining_minutes: 30 })],
      },
    });
    expect(await screen.findByText("Finishes")).toBeVisible();
  });

  it("names the printer that frees up first while none is ready", async () => {
    renderPrintersPage({
      printers: [makePrinter({ id: 1, status: "printing" })],
      summary: {
        ...EMPTY_FLEET_SUMMARY,
        printers: [cardRow({ status: "printing", current_job_id: 7, remaining_minutes: 30 })],
      },
    });
    expect(await screen.findByText(/^Next printer free: Bambu, /)).toBeVisible();
  });

  const tracked = {
    slot_key: "ams0-tray0",
    label: "AMS 0 tray 0",
    material_type: "PETG",
    material_brand: "Prusament",
    spool_filament_id: 3,
    color_hex: "#FA6831",
    spool_id: 4,
    spool_name: "Prusa Orange",
    remain_percent: 50,
  };

  it("fills a tracked feed tile from Spoolman before the printer's estimate", () => {
    renderPrintersPage({
      printers: [makePrinter({ id: 1, status: "ready" })],
      summary: {
        ...EMPTY_FLEET_SUMMARY,
        printers: [cardRow({ loaded_material_slots: [tracked] })],
      },
      spoolLevels: {
        status: "available",
        read_at: null,
        levels: [
          {
            printer_id: 1,
            slot_key: "ams0-tray0",
            spool_id: 4,
            remaining_weight: 120,
            used_weight: 880,
          },
        ],
      },
    });

    const tile = screen.getByRole("button", { name: /#4 · Prusa Orange/ });
    expect(within(tile).getByRole("meter")).toHaveAttribute("aria-valuenow", "12");
  });

  it("fills an untracked feed tile from the printer's estimate", () => {
    renderPrintersPage({
      printers: [makePrinter({ id: 1, status: "ready" })],
      summary: {
        ...EMPTY_FLEET_SUMMARY,
        printers: [
          cardRow({
            loaded_material_slots: [
              { ...tracked, spool_id: null, spool_name: null, remain_percent: 62 },
              {
                ...tracked,
                slot_key: "ams0-tray1",
                label: "AMS 0 tray 1",
                spool_id: null,
                spool_name: null,
                remain_percent: null,
              },
            ],
          }),
        ],
      },
    });

    const estimated = screen.getByRole("button", { name: /AMS 0 tray 0/ });
    expect(within(estimated).getByRole("meter")).toHaveAttribute("aria-valuenow", "62");
    const unknown = screen.getByRole("button", { name: /AMS 0 tray 1/ });
    expect(within(unknown).queryByRole("meter")).not.toBeInTheDocument();
  });

  it("says when a printer reports no filament", () => {
    renderPrintersPage({
      printers: [makePrinter({ id: 1 }), makePrinter({ id: 2, name: "Monitor" })],
      summary: {
        ...EMPTY_FLEET_SUMMARY,
        printers: [cardRow({ loaded_material_slots: [tracked] }), cardRow({ printer_id: 2 })],
      },
    });

    expect(within(fleetCard("Monitor")).getByText("No filament reported")).toBeVisible();
    expect(screen.getAllByText("No filament reported")).toHaveLength(1);
  });

  it("links the feeds that do not fit to the printer's materials", () => {
    renderPrintersPage({
      printers: [makePrinter({ id: 1 })],
      summary: {
        ...EMPTY_FLEET_SUMMARY,
        printers: [
          cardRow({
            loaded_material_slots: Array.from({ length: 16 }, (_, index) => ({
              ...tracked,
              slot_key: `tray${index}`,
            })),
          }),
        ],
      },
    });

    const feeds = within(screen.getByRole("region", { name: "Filaments" }));
    expect(feeds.getAllByRole("button")).toHaveLength(4);
    expect(feeds.getByRole("link", { name: "12 more filaments" })).toHaveAttribute(
      "href",
      "/printers/1?tab=materials",
    );
  });

  it.each([
    { status: "offline", last_error: null, advice: "Check that it is on and on your network." },
    {
      status: "offline",
      last_error: "transport error: [Errno -2]",
      advice: "Check that it is on and on your network.",
    },
    {
      status: "error",
      last_error: "printer_auth: rejected",
      advice: "Check its address and password.",
    },
  ] as const)(
    "explains an unreachable printer saved as $status with $last_error",
    ({ status, last_error, advice }) => {
      renderPrintersPage({
        printers: [makePrinter({ status, last_error })],
        summary: {
          ...EMPTY_FLEET_SUMMARY,
          printers: [cardRow({ status, next_job_name: "a.gcode" })],
        },
      });

      const card = within(fleetCard("Voron 2.4"));
      expect(card.getByText("Can’t reach this printer")).toBeVisible();
      expect(card.getByText(advice)).toBeVisible();
      expect(card.getByText("a.gcode")).toBeVisible();
      expect(card.queryByText("No active print")).toBeNull();
      expect(card.queryByText(/transport error|printer_auth/)).toBeNull();
    },
  );

  it("keeps the job of a printer that reports an error itself", () => {
    renderPrintersPage({
      printers: [makePrinter({ status: "error" })],
      summary: {
        ...EMPTY_FLEET_SUMMARY,
        printers: [cardRow({ status: "error", current_job_id: 1, current_job_name: "lid.gcode" })],
      },
    });

    expect(screen.getByText("lid.gcode")).toBeVisible();
    expect(screen.queryByText("Can’t reach this printer")).toBeNull();
  });

  it.each([
    { seen: "never", last_seen_at: null, text: "Not seen yet" },
    { seen: "in January", last_seen_at: "2026-01-05T12:30:00Z", text: /^Last seen Jan 5, / },
  ])("tells an unreachable printer was seen $seen", ({ last_seen_at, text }) => {
    renderPrintersPage({ printers: [makePrinter({ status: "offline", last_seen_at })] });

    expect(within(fleetCard("Voron 2.4")).getByText(text)).toBeVisible();
  });

  it.each([
    { reader: "an administrator", can_admin: true, links: 1 },
    { reader: "a viewer", can_admin: false, links: 0 },
  ])("offers the connection check to $reader $links times", ({ can_admin, links }) => {
    const access = { ...makePrinter().access, can_admin };
    renderPrintersPage({ printers: [makePrinter({ status: "offline", access })] });

    const checks = screen.queryAllByRole("link", { name: "Check connection" });
    expect(checks.map((check) => check.getAttribute("href"))).toEqual(
      Array.from({ length: links }, () => "/printers/1?tab=diagnostics"),
    );
  });

  it.each(["HTTP 401: Unauthorized", "invalid access code"])(
    "asks to check the address and password after a refused sign-in: %s",
    (reason) => {
      renderPrintersPage({ printers: [makePrinter({ status: "offline", last_error: reason })] });

      const advice = within(fleetCard("Voron 2.4")).getByText("Check its address and password.");
      expect(advice).toHaveAttribute("title", reason);
    },
  );

  it("opens the finished prints a printer page links to", () => {
    renderPrintersPage({ printers: [makePrinter()], path: "/printers?tab=queue&queue=recent" });

    expect(screen.getByRole("button", { name: "Recent" })).toHaveAttribute("aria-pressed", "true");
  });

  it("opens a feed's details with a link to change its spool", async () => {
    renderPrintersPage({
      printers: [makePrinter({ id: 1, status: "ready" })],
      summary: {
        ...EMPTY_FLEET_SUMMARY,
        printers: [cardRow({ loaded_material_slots: [tracked] })],
      },
      spoolLevels: {
        status: "available",
        read_at: null,
        levels: [
          {
            printer_id: 1,
            slot_key: "ams0-tray0",
            spool_id: 4,
            remaining_weight: 120,
            used_weight: 880,
          },
        ],
      },
    });

    await userEvent.click(screen.getByRole("button", { name: /#4 · Prusa Orange/ }));

    const details = await screen.findByRole("dialog", { name: "Feed AMS 0 tray 0" });
    expect(within(details).getByText("120 g · 12%")).toHaveClass("text-warning");
    expect(within(details).getByText("PETG · Prusament")).toBeVisible();
    expect(within(details).getByRole("link", { name: "Change spool" })).toHaveAttribute(
      "href",
      "/printers/1?tab=materials",
    );
  });

  it("names the bound outlet with its latest draw", () => {
    renderPrintersPage({
      printers: [makePrinter({ id: 1, status: "ready" })],
      summary: {
        ...EMPTY_FLEET_SUMMARY,
        printers: [
          cardRow({
            power: {
              connection_name: "Voron plug",
              health: "connected",
              watts: 163.5,
              observed_at: "2026-12-14T10:00:00",
            },
          }),
        ],
      },
    });

    const power = screen.getByRole("region", { name: "Power" });
    expect(power).toHaveTextContent("Voron plug164 W");
  });

  it.each([
    ["delayed", 9, "Delayed"],
    ["connected", null, "No recent reading"],
  ] as const)("explains an outlet that is %s with %s W", (health, watts, expected) => {
    renderPrintersPage({
      printers: [makePrinter({ id: 1, status: "ready" })],
      summary: {
        ...EMPTY_FLEET_SUMMARY,
        printers: [
          cardRow({
            power: { connection_name: "Voron plug", health, watts, observed_at: null },
          }),
        ],
      },
    });

    expect(screen.getByRole("region", { name: "Power" })).toHaveTextContent(expected);
  });

  it("shows only observed cooldown readings", () => {
    const printer = makePrinter();
    renderPrintersPage({
      printers: [printer],
      summary: {
        ...EMPTY_FLEET_SUMMARY,
        total_printers: 1,
        printers: [
          {
            printer_id: printer.id,
            name: printer.name,
            status: "ready",
            group: null,
            progress: null,
            loaded_slots: ["Front feed"],
            nozzle_diameter_mm: null,
            current_job_id: null,
            current_job_name: null,
            current_priority: null,
            next_job_id: null,
            next_job_name: null,
            next_priority: null,
            drain_mode: false,
            maintenance: false,
            pending_operator_release: false,
            failure_suspected: false,
            telemetry: { nozzle_c: 72, bed_c: null, part_fan_speed: 0 },
          },
        ],
      },
    });

    expect(screen.getByText("No active print")).toBeVisible();
    expect(screen.getByText("Nozzle").parentElement).toHaveTextContent("72 °C");
    expect(screen.getByText("Fan").parentElement).toHaveTextContent("0%");
    expect(screen.queryByText("Bed", { exact: true })).not.toBeInTheDocument();
    expect(screen.getByText("Front feed")).toBeVisible();
  });

  it("filters the fleet from the attention count", async () => {
    renderPrintersPage({
      printers: [
        makePrinter({ id: 1, name: "Available Voron", status: "ready" }),
        makePrinter({ id: 2, name: "Draining Voron", status: "ready", drain_mode: true }),
      ],
    });

    const filter = screen.getByRole("button", { name: /Needs attention/ });
    await userEvent.click(filter);
    expect(filter).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("link", { name: "Draining Voron" })).toBeVisible();
    expect(screen.queryByRole("link", { name: "Available Voron" })).not.toBeInTheDocument();
  });

  it("offers the way back when no printer matches", async () => {
    renderPrintersPage({
      printers: [makePrinter({ id: 1, name: "Available Voron", status: "ready" })],
    });

    await userEvent.click(screen.getByRole("button", { name: /Needs attention/ }));
    expect(screen.getByText("No matching printers")).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(screen.getByRole("link", { name: "Available Voron" })).toBeVisible();
  });

  it("omits artwork when the preference explicitly disables it", () => {
    window.localStorage.setItem("printstash.printer-card.show-image", "false");
    const plain = renderPrintersPage({
      printers: [makePrinter({ model_name: "Bambu Lab P1S" })],
    });
    expect(screen.queryByRole("img")).not.toBeInTheDocument();
    plain.unmount();

    window.localStorage.setItem("printstash.printer-card.show-image", "true");
    renderPrintersPage({ printers: [makePrinter({ model_name: "Voron 2.4" })] });
    expect(screen.getByAltText("Voron 2.4 printer")).toBeInTheDocument();
  });

  it("defaults to local FDM artwork for an unknown model", () => {
    renderPrintersPage({ printers: [makePrinter()] });
    expect(screen.getByAltText("Printer")).toHaveAttribute("src", printerArtwork(null).imageUrl);
  });

  it("loads the exact P1S cover only after enabling model artwork", () => {
    renderPrintersPage({ printers: [makePrinter({ model_name: "Bambu Lab P1S" })] });
    expect(screen.getByRole("img", { name: "Bambu Lab P1S printer" })).toHaveAttribute(
      "src",
      printerArtwork(null).imageUrl,
    );

    act(() => writePrinterCardImagePreference(true));

    expect(screen.getByAltText("Bambu Lab P1S printer")).toHaveAttribute(
      "src",
      expect.stringContaining("/BBL/Bambu%20Lab%20P1S_cover.png"),
    );
    fireEvent.error(screen.getByAltText("Bambu Lab P1S printer"));
    expect(screen.getByAltText("Bambu Lab P1S printer")).toHaveAttribute(
      "src",
      printerArtwork(null).imageUrl,
    );
  });

  it("lets the user pick a model from the list when nothing was detected", async () => {
    const user = userEvent.setup();
    renderPrintersPage({ printers: [makePrinter()] });

    await chooseCardAction("Voron 2.4", "Set model");
    const picker = screen.getByRole("dialog", { name: "Choose printer model" });
    await user.type(within(picker).getByRole("searchbox"), "Voron 2.4");
    await user.click(within(picker).getByRole("button", { name: "Voron 2.4" }));

    await waitFor(() => expect(requestsWithMethod("PATCH")).toHaveLength(1));
    const patched = requestsWithMethod("PATCH")[0]!;
    expect(patched.url).toBe("/api/v1/printers/1");
    const payload: PrinterUpdate = JSON.parse(patched.body);
    expect(payload).toEqual({ model_name: "Voron 2.4" });
  });

  it("reviews a competing quick model edit inside its dialog", async () => {
    const user = userEvent.setup();
    const original = makePrinter();
    let latest = makePrinter({ model_name: "Other model", edit_version: 2 });
    let patches = 0;
    const headers: Headers[] = [];
    const changes: PrinterUpdate[] = [];
    fetchMock.mockImplementation((input, init) => {
      const url = String(input);
      if (init?.method === "PATCH") {
        headers.push(new Headers(init.headers));
        changes.push(JSON.parse(String(init.body)));
        patches += 1;
        if (patches === 1)
          return Promise.resolve(
            new Response(JSON.stringify({ detail: "edit_conflict" }), { status: 412 }),
          );
        latest = { ...latest, model_name: "Homebrew CoreXY", edit_version: 3 };
        return Promise.resolve(printerResponse(latest));
      }
      const value = url.endsWith("/fleet/summary")
        ? EMPTY_FLEET_SUMMARY
        : url.endsWith("/printers")
          ? [latest]
          : latest;
      return Promise.resolve(
        new Response(JSON.stringify(value), { headers: { "content-type": "application/json" } }),
      );
    });
    renderPrintersPage({ printers: [original] });
    await chooseCardAction("Voron 2.4", "Set model");
    await user.click(screen.getByRole("button", { name: "Use custom model" }));
    const dialog = screen.getByRole("dialog", { name: "Custom printer model" });
    await user.type(within(dialog).getByRole("textbox", { name: "Manufacturer" }), "Homebrew");
    await user.type(within(dialog).getByRole("textbox", { name: "Model" }), "CoreXY");
    await user.click(within(dialog).getByRole("button", { name: "Use this model" }));
    await user.click(
      await within(dialog).findByRole("button", { name: "Review current settings" }),
    );
    expect(await within(dialog).findByText("Other model")).toBeVisible();
    expect(within(dialog).getByRole("button", { name: "Use this model" })).toBeDisabled();
    expect(within(dialog).getByRole("textbox", { name: "Manufacturer" })).toHaveValue("Homebrew");
    expect(within(dialog).getByRole("textbox", { name: "Model" })).toHaveValue("CoreXY");
    expect(patches).toBe(1);
    await user.click(within(dialog).getByRole("button", { name: "Save revised changes" }));
    await waitFor(() =>
      expect(
        screen.queryByRole("dialog", { name: "Custom printer model" }),
      ).not.toBeInTheDocument(),
    );
    expect(changes[1]).toEqual({ model_name: "Homebrew CoreXY" });
    expect(patches).toBe(2);
    expect(headers[0]?.get("If-Match")).toBe(`"printer-1-e${original.edit_epoch}-v1"`);
    expect(headers[1]?.get("If-Match")).toBe(`"printer-1-e${original.edit_epoch}-v2"`);
  });

  it("falls back to a custom text field for a model not in the list", async () => {
    renderPrintersPage({ printers: [makePrinter()] });

    await chooseCardAction("Voron 2.4", "Set model");
    await userEvent.click(screen.getByRole("button", { name: "Use custom model" }));
    await userEvent.type(screen.getByRole("textbox", { name: "Model" }), "Homebrew CoreXY");
    await userEvent.click(screen.getByRole("button", { name: "Use this model" }));

    await waitFor(() => expect(requestsWithMethod("PATCH")).toHaveLength(1));
    const patched = requestsWithMethod("PATCH")[0]!;
    expect(patched.url).toBe("/api/v1/printers/1");
    const payload: PrinterUpdate = JSON.parse(patched.body);
    expect(payload).toEqual({ model_name: "Homebrew CoreXY" });
  });
});

describe("PrintersPage", () => {
  beforeAll(async () => {
    // Resolve the editor's lazy module before querying its controls.
    await import("@/components/printer-settings/printer-settings");
    await import("@/features/printers/energy");
    await import("@/components/fleet-add-job");
  });

  const monitors = [
    { label: "Creality LAN", printer: aCrealityPrinter(), address: "ws://192.168.1.50:9999" },
    { label: "Duet 3 SBC", printer: aDuetPrinter(), address: "http://192.168.1.50" },
    { label: "Flashforge", printer: aFlashforgePrinter(), address: "http://192.168.1.50:8898" },
    { label: "UltiMaker", printer: anUltiMakerPrinter(), address: "http://192.168.1.50" },
    { label: "Raise3D", printer: aRaise3DPrinter(), address: "http://192.168.1.50:10800" },
  ];

  it.each(monitors)("shows $label as read-only", ({ printer, label, address }) => {
    renderPrintersPage({ printers: [printer] });

    expect(screen.getByText(`${label} · Read-only · ${address}`)).toBeVisible();
  });

  it.each(monitors)("hides a restricted $label address", ({ printer, label }) => {
    const access = printerAccess({
      role: "view",
      can_print: false,
      can_control: false,
      can_admin: false,
    });
    renderPrintersPage({ printers: [{ ...printer, access }], auth: MEMBER_AUTH });
    expect(screen.getByText(`${label} · Read-only`)).toBeVisible();
    expect(screen.queryByText(/192\.168\.1\.50/)).toBeNull();
    openCardMenu(printer.name);
    expect(screen.queryByRole("menuitem", { name: "Edit connection" })).toBeNull();
  });

  it.each([
    { view: "Active", state: "printing" },
    { view: "Recent", state: "completed" },
  ] as const)("keeps monitor jobs identifiable in the $view queue", async ({ view, state }) => {
    const monitor = aFlashforgePrinter({ group: "Workshop" });
    const queue = [
      aPrintJob({ state, source: "external", remote_filename: "external.gcode" }),
      aPrintJob({ id: 2, state, printer_id: 2, remote_filename: "other.gcode" }),
    ];
    const printers = [monitor, makePrinter({ id: 2 })];
    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/fleet/queue")) return Response.json(queue);
      if (url.includes("/fleet/summary")) return Response.json(EMPTY_FLEET_SUMMARY);
      return Response.json(printers);
    });
    renderPrintersPage({
      printers,
      jobs: queue,
      path: "/printers?tab=queue",
    });

    await userEvent.click(screen.getByRole("button", { name: view }));

    const jobs = within(screen.getByRole("region", { name: `${view} print jobs` }));
    expect(jobs.getByText(monitor.name)).toBeVisible();
    await userEvent.selectOptions(screen.getByLabelText("Printer"), String(monitor.id));
    expect(jobs.queryByRole("button", { name: "Resolve" })).toBeNull();
    expect(jobs.getByText("external.gcode")).toBeVisible();
    expect(jobs.queryByText("other.gcode")).toBeNull();
    await userEvent.selectOptions(screen.getByLabelText("Group"), "Workshop");
    expect(jobs.getByText("external.gcode")).toBeVisible();
    expect(jobs.queryByText("other.gcode")).toBeNull();
  });

  it("keeps a printable destination in a mixed fleet", async () => {
    renderPrintersPage({
      printers: [aFlashforgePrinter(), makePrinter({ id: 2 })],
      path: "/printers?tab=queue",
    });
    const queue = within(screen.getByRole("region", { name: "Queued print jobs" }));
    await userEvent.click(queue.getByRole("button", { name: "Add to queue" }));
    const destination = await screen.findByRole("button", { name: "Printer" }, { timeout: 5000 });
    await userEvent.click(destination);
    const targets = within(screen.getByRole("listbox", { name: "Printer" }));
    expect(targets.getByRole("option", { name: /Voron 2.4/ })).toBeVisible();
    expect(targets.queryByRole("option", { name: /AD5X/ })).toBeNull();
  });

  it("shows the Flashforge connection without printer controls", async () => {
    renderPrintersPage({ printers: [aFlashforgePrinter()] });
    expect(screen.getByText(/http:\/\/192\.168\.1\.50:8898/)).toBeVisible();
    await chooseCardAction("AD5X", "Edit connection");
    const settings = within(screen.getByRole("dialog", { name: "Edit printer connection" }));
    expect(await settings.findByLabelText("URL")).toHaveValue("http://192.168.1.50:8898");
    expect(settings.getByLabelText("Printer serial")).toHaveValue("TEST-AD5X");
    expect(settings.getByLabelText("Check code")).toHaveValue("");
    expect(settings.getByLabelText("Notes")).toBeEnabled();
    expect(settings.queryByText("Read the loaded filament from the printer")).toBeNull();
    expect(settings.queryByText("Wait until the bed is released")).toBeNull();
    expect(requestsWithMethod("POST")).toHaveLength(0);
    expect(requestsWithMethod("PATCH")).toHaveLength(0);
  });

  it.each([ADMIN_AUTH, MEMBER_AUTH])(
    "excludes monitoring-only printers from queue targets for $user.username",
    (auth) => {
      renderPrintersPage({
        printers: monitors.map(({ printer }, index) => ({ ...printer, id: index + 1 })),
        auth,
        path: "/printers?tab=queue",
      });
      expect(screen.getByRole("tab", { name: "Queue" })).toHaveAttribute("aria-selected", "true");
      expect(screen.queryAllByRole("button", { name: "Add to queue" })).toHaveLength(0);
    },
  );

  describe("removing a printer", () => {
    async function selectAction(name: string, action: "Edit connection" | "Remove printer") {
      await chooseCardAction(name, action);
    }

    it("asks before removing", async () => {
      renderPrintersPage({ printers: [makePrinter()] });

      await selectAction("Voron 2.4", "Remove printer");

      expect(screen.getByRole("dialog", { name: "Remove printer?" })).toBeInTheDocument();
      expect(requestsWithMethod("DELETE")).toHaveLength(0);
    });

    it("keeps removal available from connection settings", async () => {
      renderPrintersPage({ printers: [makePrinter()] });

      await selectAction("Voron 2.4", "Edit connection");
      const settings = screen.getByRole("dialog", { name: "Edit printer connection" });
      await userEvent.click(
        await within(settings).findByRole("button", { name: "Remove printer" }),
      );

      expect(
        await screen.findByText('"Voron 2.4" will be removed from PrintStash.'),
      ).toBeInTheDocument();
    });

    it("assigns the outlet picked in connection settings when they are saved", async () => {
      const probeId = "460277d9-60c7-41de-aa68-e15d6d900b2c";
      const expires = new Date(Date.now() + 300_000).toISOString();
      const plug = (id: number, name: string) => ({
        id,
        name,
        version: 1,
        provider: "shelly",
        allow_http: true,
        last_success: null,
        health: "connected",
        error_code: null,
      });
      const acceptance = Promise.withResolvers<void>();
      const sample = Promise.withResolvers<void>();
      const write = Promise.withResolvers<void>();
      fetchMock.mockImplementation(async (input, init) => {
        const url = String(input);
        const method = init?.method ?? "GET";
        if (method === "PUT") await write.promise;
        if (method === "POST") await acceptance.promise;
        if (url.includes("/sensors?")) await sample.promise;
        const body =
          method === "PATCH"
            ? makePrinter({ edit_version: 2 })
            : method === "PUT"
              ? { ...OUTLET_BINDING, id: 8, connection_id: 5 }
              : method === "POST"
                ? { job_id: "probe", probe_id: probeId, expires_at: expires }
                : url.includes("/energy-binding")
                  ? { ...OUTLET_BINDING }
                  : url.includes("/sensors?")
                    ? {
                        probe_id: probeId,
                        expires_at: expires,
                        health: "connected",
                        error_code: null,
                        bindable: true,
                        sensors: [
                          {
                            entity_id: "switch:0",
                            name: null,
                            quantity: "power",
                            value: 9000,
                            unit: "W",
                            observed_at: "2026-12-14T10:00:00Z",
                            verified_time: true,
                          },
                        ],
                      }
                    : url.includes("/energy/connections")
                      ? { items: [plug(4, "Voron plug"), plug(5, "Spare plug")], next_cursor: null }
                      : url.includes("/fleet/summary")
                        ? EMPTY_FLEET_SUMMARY
                        : [makePrinter()];
        return Promise.resolve(
          new Response(JSON.stringify(body), {
            status: method === "POST" ? 202 : 200,
            headers: { "content-type": "application/json" },
          }),
        );
      });
      renderPrintersPage({ printers: [makePrinter()] });

      await selectAction("Voron 2.4", "Edit connection");
      const settings = screen.getByRole("dialog", { name: "Edit printer connection" });
      const power = await within(settings).findByRole("region", { name: "Power" });
      const outlet = within(power).getByRole("combobox", { name: "Outlet" });
      await waitFor(() => expect(outlet).toHaveValue("4"));

      const save = within(settings).getByRole("button", { name: "Save changes" });
      await userEvent.selectOptions(outlet, "5");
      expect(save).toBeDisabled();
      acceptance.resolve();
      await waitFor(() =>
        expect(fetchMock.mock.calls.some(([input]) => String(input).includes("/sensors?"))).toBe(
          true,
        ),
      );
      expect(save).toBeDisabled();
      sample.resolve();
      expect(
        await within(power).findByText("Reads 9.0 W now. Assigned when you save."),
      ).toBeVisible();
      expect(requestsWithMethod("PUT")).toEqual([]);
      expect(save).toBeEnabled();
      await userEvent.click(save);
      await waitFor(() => expect(requestsWithMethod("PUT")).toHaveLength(1));
      expect(outlet).toBeDisabled();
      write.resolve();

      await waitFor(() =>
        expect(
          screen.queryByRole("dialog", { name: "Edit printer connection" }),
        ).not.toBeInTheDocument(),
      );
      expect(requestsWithMethod("PUT")).toEqual([
        expect.objectContaining({
          url: "/api/v1/printers/1/energy-binding",
          body: JSON.stringify({ probe_id: probeId, previous_id: 7, immediate: false }),
        }),
      ]);
    });

    it("leaves outlets out of connection settings for a printer admin who is not a superuser", async () => {
      renderPrintersPage({
        auth: MEMBER_AUTH,
        printers: [
          makePrinter({
            access: {
              role: "admin",
              can_view: true,
              can_print: true,
              can_control: true,
              can_admin: true,
            },
          }),
        ],
      });

      await selectAction("Voron 2.4", "Edit connection");
      const settings = screen.getByRole("dialog", { name: "Edit printer connection" });
      await within(settings).findByRole("button", { name: "Remove printer" });

      expect(within(settings).queryByRole("region", { name: "Power" })).not.toBeInTheDocument();
      expect(fetchMock.mock.calls.some(([input]) => String(input).includes("/energy"))).toBe(false);
    });

    it("keeps the printer when removal is canceled", async () => {
      renderPrintersPage({ printers: [makePrinter()] });

      await selectAction("Voron 2.4", "Remove printer");
      const dialog = screen.getByRole("dialog", { name: "Remove printer?" });
      await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));

      expect(screen.getByRole("link", { name: "Voron 2.4" })).toBeVisible();
      expect(requestsWithMethod("DELETE")).toHaveLength(0);
    });

    it("removes the selected printer once confirmed", async () => {
      renderPrintersPage({
        printers: [makePrinter(), makePrinter({ id: 2, name: "Lab Klipper" })],
      });
      await selectAction("Lab Klipper", "Remove printer");
      const dialog = await screen.findByRole("dialog", { name: "Remove printer?" });
      expect(dialog).toHaveAccessibleDescription('"Lab Klipper" will be removed from PrintStash.');
      await userEvent.click(within(dialog).getByRole("button", { name: "Remove" }));

      await waitFor(() => expect(requestsWithMethod("DELETE")).toHaveLength(1));
      expect(requestsWithMethod("DELETE")[0]!.url).toBe("/api/v1/printers/2");
    });

    it("offers no removal to somebody who may not administer it", async () => {
      // The connection is visible, while administrative actions remain unavailable.
      renderPrintersPage({
        auth: MEMBER_AUTH,
        printers: [
          makePrinter({
            access: {
              role: "print",
              can_view: true,
              can_print: true,
              can_control: false,
              can_admin: false,
            },
          }),
        ],
      });

      openCardMenu("Voron 2.4");

      expect(screen.getByRole("menuitem", { name: "Open page" })).toBeVisible();
      expect(screen.queryByRole("menuitem", { name: "Remove printer" })).not.toBeInTheDocument();
      expect(screen.queryByRole("menuitem", { name: "Edit connection" })).not.toBeInTheDocument();
      expect(requestsWithMethod("DELETE")).toEqual([]);
    });

    it("offers administration only on printers the member can administer", async () => {
      const managed = makePrinter();
      const viewOnly = makePrinter({
        id: 2,
        name: "View-only printer",
        access: {
          role: "view",
          can_view: true,
          can_print: false,
          can_control: false,
          can_admin: false,
        },
      });
      renderPrintersPage({ auth: MEMBER_AUTH, printers: [managed, viewOnly] });

      openCardMenu(viewOnly.name);
      const menu = await screen.findByRole("menu");
      expect(within(menu).getByRole("menuitem", { name: "Open page" })).toHaveAttribute(
        "href",
        "/printers/2",
      );
      expect(
        within(menu).queryByRole("menuitem", { name: "Remove printer" }),
      ).not.toBeInTheDocument();
    });

    it("shows the empty state before the first printer is added", async () => {
      renderPrintersPage();

      expect(screen.getByText("No printers configured yet.")).toBeVisible();
    });
  });

  describe("when printers fail to load", () => {
    it("shows one error with Retry instead of an empty fleet", async () => {
      renderPrintersPage({ printersFailed: true });

      expect(await screen.findByRole("alert")).toHaveTextContent("Printers could not be loaded.");
      expect(screen.getByRole("button", { name: "Retry" })).toBeVisible();
      expect(screen.queryByText("No printers configured yet.")).toBeNull();
    });
  });

  describe("the fleet tabs", () => {
    it("offers the queue to somebody who may print", async () => {
      renderPrintersPage({ printers: [makePrinter()] });

      expect(screen.getByRole("tab", { name: "Queue" })).toBeInTheDocument();
    });

    it("offers maintenance to somebody who may administer a printer", async () => {
      renderPrintersPage({ printers: [makePrinter()] });

      expect(screen.getByRole("tab", { name: "Maintenance" })).toBeInTheDocument();
    });

    it("has no separate management tab; actions live in the card menu", async () => {
      renderPrintersPage({ printers: [makePrinter()] });

      expect(screen.queryByRole("tab", { name: "Manage printers" })).not.toBeInTheDocument();
      openCardMenu("Voron 2.4");
      expect(screen.getByRole("menuitem", { name: "Remove printer" })).toBeVisible();
    });

    it("opens the queue when it is chosen", async () => {
      renderPrintersPage({ printers: [makePrinter()] });

      await userEvent.click(screen.getByRole("tab", { name: "Queue" }));

      expect(screen.getByRole("tab", { name: "Queue" })).toHaveAttribute("aria-selected", "true");
    });

    it("records the chosen tab in the address", async () => {
      renderPrintersPage({ printers: [makePrinter()] });

      await userEvent.click(screen.getByRole("tab", { name: "Maintenance" }));

      expect(screen.getByTestId("location-search")).toHaveTextContent("?tab=maintenance");
    });

    it("reopens the tab named in the address after a reload", async () => {
      renderPrintersPage({ printers: [makePrinter()], path: "/printers?tab=analytics" });

      expect(screen.getByRole("tab", { name: "Fleet analytics" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
    });

    it("drops the tab from the address on returning to the fleet", async () => {
      renderPrintersPage({ printers: [makePrinter()], path: "/printers?tab=maintenance" });

      await userEvent.click(screen.getByRole("tab", { name: "Fleet" }));

      expect(screen.getByTestId("location-search")).toBeEmptyDOMElement();
    });

    it("opens the fleet when the address names a tab the person may not see", async () => {
      renderPrintersPage({
        printers: [makePrinter()],
        auth: MEMBER_AUTH,
        path: "/printers?tab=analytics",
      });

      expect(screen.getByRole("tab", { name: "Fleet" })).toHaveAttribute("aria-selected", "true");
    });

    it("opens the fleet for an unknown tab in the address", async () => {
      renderPrintersPage({ printers: [makePrinter()], path: "/printers?tab=nonsense" });

      expect(screen.getByRole("tab", { name: "Fleet" })).toHaveAttribute("aria-selected", "true");
    });
  });
});
