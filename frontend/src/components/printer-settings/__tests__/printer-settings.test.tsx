/** Monitoring settings edit the stored LAN connection without exposing a saved credential or offering unsupported printer commands. */
import "@testing-library/jest-dom/vitest";
import { fireEvent, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  aCrealityPrinter,
  aDuetPrinter,
  aFlashforgePrinter,
  aPrinter,
  aRaise3DPrinter,
  anUltiMakerPrinter,
} from "@/test-support/factories";
import { PRINTER_SETUP_OPTIONS, setupProviderFields } from "@/lib/printer-providers";
import { json, memberSession, renderApp, type RenderAppOptions } from "@/test-support/render";
import { PrinterSettings } from "../printer-settings";

function showSettings(
  { routes, ...options }: RenderAppOptions = {},
  printer = aFlashforgePrinter(),
) {
  return renderApp(<PrinterSettings printer={printer} canEdit />, {
    ...options,
    routes: {
      "GET /api/v1/printer-profiles": json([]),
      "PATCH /api/v1/printers/1": (_url, init) => {
        const {
          flashforge_url,
          flashforge_serial,
          creality_url,
          duet_url,
          duet_password,
          ultimaker_url,
          raise3d_url,
        } = JSON.parse(String(init?.body));
        return json({
          ...printer,
          creality_url: creality_url ?? printer.creality_url,
          duet_url: duet_url ?? printer.duet_url,
          has_duet_password: duet_password === null ? false : printer.has_duet_password,
          ultimaker_url: ultimaker_url ?? printer.ultimaker_url,
          raise3d_url: raise3d_url ?? printer.raise3d_url,
          flashforge_url: flashforge_url ?? printer.flashforge_url,
          flashforge_serial: flashforge_serial ?? printer.flashforge_serial,
          edit_version: 2,
        });
      },
      ...routes,
    },
  });
}

describe("PrinterSettings", () => {
  afterEach(() => vi.unstubAllGlobals());

  it.each([
    aFlashforgePrinter(),
    aDuetPrinter(),
    aCrealityPrinter(),
    anUltiMakerPrinter(),
    aRaise3DPrinter(),
  ])("omits scheduling from monitoring-only settings for $provider", (printer) => {
    const { requests } = showSettings({}, printer);
    expect(screen.queryByText("Scheduling & release")).toBeNull();
    expect(screen.queryByText("Wait until the bed is released")).toBeNull();
    expect(screen.queryByText("Read the loaded filament from the printer")).toBeNull();
    expect(screen.getByLabelText("Notes")).toBeEnabled();
    expect(requests().every(({ method }) => method === "GET")).toBe(true);
  });

  it("unlocks scheduling when sending is allowed, without losing an edit", async () => {
    const watched = aFlashforgePrinter();
    const { rerender } = showSettings({}, watched);
    await userEvent.type(screen.getByLabelText("Notes"), "Vent fan");
    expect(screen.queryByText("Scheduling & release")).toBeNull();

    rerender(
      <PrinterSettings
        canEdit
        printer={{
          ...watched,
          operator_release_required: true,
          capabilities: { ...watched.capabilities, can_upload: true, can_start: true },
        }}
      />,
    );

    expect(await screen.findByRole("heading", { name: "Scheduling & release" })).toBeVisible();
    expect(screen.getByLabelText("Notes")).toHaveValue("Vent fan");
    expect(screen.getByRole("switch", { name: "Wait until the bed is released" })).toBeChecked();
    expect(
      within(screen.getByRole("navigation", { name: "Settings sections" })).getAllByRole("img", {
        name: "Unsaved changes",
      }),
    ).toHaveLength(1);
  });

  it.each([
    { asks: true, labels: 1 },
    { asks: false, labels: 0 },
  ])("offers $labels bed label when waiting for a clear bed is $asks", ({ asks, labels }) => {
    showSettings({}, aPrinter({ operator_release_required: asks }));

    expect(screen.queryAllByRole("button", { name: "Bed label" })).toHaveLength(labels);
  });

  it("orders its sections as its navigation does", () => {
    showSettings();
    const nav = within(screen.getByRole("navigation", { name: "Settings sections" }));
    const listed = nav.getAllByRole("button").map((button) => button.textContent ?? "");
    const shown = screen
      .getAllByRole("heading")
      .map((heading) => heading.textContent ?? "")
      .filter((heading) => listed.includes(heading));

    expect(shown.length).toBeGreaterThan(3);
    expect(shown).toEqual(listed.filter((name) => shown.includes(name)));
  });

  it("keeps the save bar after the cards that save by themselves", async () => {
    renderApp(
      <PrinterSettings
        printer={aPrinter({ id: 7 })}
        canEdit
        companions={[{ id: "failureAlerts", content: <h2>Failure alerts</h2> }]}
      />,
      { routes: { "GET /api/v1/printer-profiles": json([]) } },
    );

    fireEvent.input(screen.getByLabelText("Notes"), { target: { value: "Left of the door" } });
    const card = screen.getByRole("heading", { name: "Failure alerts" });
    const save = screen.getByRole("button", { name: "Save changes" });
    const nav = screen.getByRole("navigation", { name: "Settings sections" });

    expect(within(nav).getByRole("button", { name: "Failure alerts" })).toBeVisible();
    expect(screen.getByLabelText("Notes").compareDocumentPosition(card)).toBe(
      Node.DOCUMENT_POSITION_FOLLOWING,
    );
    expect(card.compareDocumentPosition(save)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  });

  describe("the save bar", () => {
    const save = () => screen.queryByRole("button", { name: "Save changes" });

    it("appears with the first change", async () => {
      showSettings();
      expect(save()).not.toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Discard changes" })).not.toBeInTheDocument();

      await userEvent.type(screen.getByLabelText("Notes"), "L");

      expect(save()).toBeEnabled();
      expect(screen.getByText("Unsaved changes")).toBeVisible();
    });

    it("goes away when the change is typed back", async () => {
      showSettings();
      await userEvent.type(screen.getByLabelText("Notes"), "L");
      await userEvent.clear(screen.getByLabelText("Notes"));
      expect(save()).not.toBeInTheDocument();
    });

    it("goes away with a discarded draft", async () => {
      const { requestsWithMethod } = showSettings();
      await userEvent.type(screen.getByLabelText("Notes"), "Left of the door");
      await userEvent.click(screen.getByRole("button", { name: "Discard changes" }));

      expect(screen.getByLabelText("Notes")).toHaveValue("");
      expect(save()).not.toBeInTheDocument();
      expect(requestsWithMethod("PATCH")).toHaveLength(0);
    });

    it("goes away once the server has saved the change", async () => {
      showSettings({}, aDuetPrinter());
      fireEvent.input(screen.getByLabelText("Name"), { target: { value: "Printer 2" } });
      await userEvent.click(screen.getByRole("button", { name: "Save changes" }));

      expect(await screen.findByText("Printer settings saved")).toBeVisible();
      expect(save()).not.toBeInTheDocument();
    });

    it("stays while a refused change is still unsaved", async () => {
      showSettings({
        routes: { "PATCH /api/v1/printers/1": json({ detail: "invalid" }, 400) },
      });
      await userEvent.type(screen.getByLabelText("Notes"), "Left of the door");
      await userEvent.click(screen.getByRole("button", { name: "Save changes" }));

      expect(await screen.findByRole("alert")).toBeVisible();
      expect(save()).toBeEnabled();
    });
  });

  it("saves the form from the bar outside it", async () => {
    const { requestsWithMethod } = showSettings();
    await userEvent.type(screen.getByLabelText("Notes"), "Left of the door");
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));

    expect(await screen.findByText("Printer settings saved")).toBeVisible();
    expect(JSON.parse(requestsWithMethod("PATCH")[0].body)).toEqual({ notes: "Left of the door" });
  });

  it("shows the address a slicer uses for this printer", () => {
    showSettings({}, aPrinter({ id: 7 }));

    const nav = within(screen.getByRole("navigation", { name: "Settings sections" }));

    expect(nav.getByRole("button", { name: "Send from your slicer" })).toBeVisible();
    expect(screen.getByText(`${window.location.origin}/slicer/printers/7`)).toBeVisible();
    expect(screen.getByRole("link", { name: "Create slicer key" })).toHaveAttribute(
      "href",
      "/settings?section=api&printer=7",
    );
  });

  it("offers no slicer address for a printer that cannot be sent prints", () => {
    showSettings({}, aFlashforgePrinter());

    expect(screen.queryByText("Send from your slicer")).toBeNull();
  });

  const monitors = [
    {
      label: "UltiMaker",
      printer: anUltiMakerPrinter(),
      address: "http://192.168.1.50",
      next: "https://printer",
      field: "ultimaker_url",
      credentialRows: 0,
    },
    {
      label: "Raise3D",
      printer: aRaise3DPrinter(),
      address: "http://192.168.1.50:10800",
      next: "https://printer:10801",
      field: "raise3d_url",
      credentialRows: 1,
    },
    {
      label: "Creality LAN",
      printer: aCrealityPrinter(),
      address: "ws://192.168.1.50:9999",
      next: "ws://printer:80",
      field: "creality_url",
      credentialRows: 0,
    },
    {
      label: "Duet 3 SBC",
      printer: aDuetPrinter(),
      address: "http://192.168.1.50",
      next: "https://printer:8080",
      field: "duet_url",
      credentialRows: 1,
    },
  ];

  it.each(monitors)("edits only the $label address", async ({ printer, address, next, field }) => {
    const { requestsWithMethod } = showSettings({}, printer);
    const input = screen.getByLabelText(/^URL/);
    expect(input).toHaveValue(address);

    fireEvent.input(input, { target: { value: ` ${next} ` } });
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));

    expect(await screen.findByText("Printer settings saved")).toBeVisible();
    expect(input).toHaveValue(next);
    expect(JSON.parse(requestsWithMethod("PATCH")[0]!.body)).toEqual({ [field]: next });
  });

  const passwords = [
    { label: "Duet", printer: aDuetPrinter(), input: /^Duet password/, field: "duet_password" },
    {
      label: "Raise3D",
      printer: aRaise3DPrinter(),
      input: /^Raise3D password/,
      field: "raise3d_password",
    },
  ];

  it("removes the saved Duet password only on save", async () => {
    const { requestsWithMethod } = showSettings({}, aDuetPrinter());
    const password = screen.getByLabelText(/^Duet password/);
    await userEvent.click(screen.getByRole("switch", { name: "Remove saved password" }));
    expect(password).toBeDisabled();
    expect(requestsWithMethod("PATCH")).toHaveLength(0);
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByText("Printer settings saved")).toBeVisible();
    expect(JSON.parse(requestsWithMethod("PATCH")[0]!.body)).toEqual({ duet_password: null });
    expect(screen.queryByText("Remove saved password")).toBeNull();
    expect(screen.getByLabelText(/^Duet password/)).toHaveAttribute(
      "placeholder",
      "Not configured",
    );
  });

  it("lets the operator undo password removal before saving", async () => {
    const { requestsWithMethod } = showSettings({}, aDuetPrinter());
    const toggle = screen.getByRole("switch", { name: "Remove saved password" });
    await userEvent.click(toggle);
    await userEvent.click(toggle);
    expect(screen.getByLabelText(/^Duet password/)).toBeEnabled();
    fireEvent.input(screen.getByLabelText("Name"), { target: { value: "Printer 2" } });
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByText("Printer settings saved")).toBeVisible();
    expect(JSON.parse(requestsWithMethod("PATCH")[0]!.body)).toEqual({ name: "Printer 2" });
  });

  it.each([
    {
      label: "Flashforge",
      printer: aFlashforgePrinter({ has_flashforge_check_code: false }),
      hint: "Enter the check code to reconnect.",
      field: /^Check code/,
    },
    {
      label: "Raise3D",
      printer: aRaise3DPrinter({ has_raise3d_password: false }),
      hint: "Enter the API password to reconnect.",
      field: /^Raise3D password/,
    },
  ])("guides recovery of the missing $label credential", ({ printer, hint, field }) => {
    showSettings({}, printer);
    expect(screen.getByText(hint)).toBeVisible();
    const secret = screen.getByLabelText(field);
    expect(secret).not.toBeRequired();
    const address = screen.getByLabelText(/^URL/);
    fireEvent.input(address, { target: { value: "http://new.local:8898" } });
    expect(secret).toBeRequired();
  });

  it.each(passwords)("replaces only the $label password", async ({ printer, input, field }) => {
    const { requestsWithMethod } = showSettings({}, printer);
    const password = screen.getByLabelText(input);
    expect(password).not.toBeRequired();
    expect(password).toHaveAttribute("type", "password");
    expect(password).toHaveValue("");
    expect(password).toHaveAttribute("placeholder", "Unchanged");

    await userEvent.type(password, " test-password ");
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));

    expect(await screen.findByText("Printer settings saved")).toBeVisible();
    expect(password).toHaveValue("");
    expect(JSON.parse(requestsWithMethod("PATCH")[0]!.body)).toEqual({
      [field]: " test-password ",
    });
  });

  it.each([
    { label: "Duet", printer: aDuetPrinter({ has_duet_password: false }) },
    { label: "Raise3D", printer: aRaise3DPrinter({ has_raise3d_password: false }) },
  ])("identifies an unset $label password", ({ printer }) => {
    showSettings({}, printer);

    expect(screen.getByLabelText(/password/i)).toHaveAttribute("placeholder", "Not configured");
    expect(screen.queryByText("Leave blank to keep current value")).toBeNull();
  });

  it.each([aCrealityPrinter(), anUltiMakerPrinter()])(
    "omits credential inputs for $provider",
    (printer) => {
      showSettings({}, printer);

      expect(screen.queryByLabelText(/password|key|code|serial/i)).toBeNull();
      expect(screen.queryByText("Leave blank to keep current value")).toBeNull();
    },
  );

  it.each(monitors)("protects the $label connection from delegated edits", ({ printer }) => {
    showSettings({ auth: memberSession() }, printer);

    expect(screen.getByLabelText(/^URL/)).toBeDisabled();
    expect(screen.queryByLabelText(/password/i, { selector: "input:enabled" })).toBeNull();
    expect(screen.getByLabelText("Name")).toBeEnabled();
    expect(
      screen.getByText("Only a PrintStash administrator can change this connection."),
    ).toBeVisible();
  });

  it.each(passwords)("rejects an invalid $label password change", async ({ printer, input }) => {
    const { requestsWithMethod } = showSettings({}, printer);
    const password = screen.getByLabelText(input);

    fireEvent.input(password, { target: { value: "   " } });
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));

    expect(password).toHaveFocus();
    expect(password).toHaveAttribute("aria-invalid", "true");
    expect(requestsWithMethod("PATCH")).toHaveLength(0);
  });

  it.each(monitors)("rejects invalid $label connection edits", async ({ printer }) => {
    const { requestsWithMethod } = showSettings({}, printer);
    const input = screen.getByLabelText(/^URL/);

    fireEvent.input(input, { target: { value: "http://printer/status" } });
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));

    expect(input).toHaveFocus();
    expect(input).toHaveAttribute("aria-invalid", "true");
    expect(requestsWithMethod("PATCH")).toHaveLength(0);
  });

  it.each(monitors)(
    "reviews the $label connection after a conflict",
    async ({ printer, next, field, credentialRows }) => {
      showSettings(
        {
          routes: {
            "PATCH /api/v1/printers/1": json({ detail: "edit_conflict" }, 412),
            "GET /api/v1/printers/1": json({ ...printer, [field]: next, edit_version: 2 }),
          },
        },
        printer,
      );

      await userEvent.type(screen.getByLabelText("Name"), " edited");
      await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
      await userEvent.click(await screen.findByRole("button", { name: "Review current settings" }));

      const review = within(screen.getByRole("status", { name: "Current printer settings" }));
      expect(await review.findByText(next)).toBeVisible();
      expect(review.queryByText("Printer serial")).toBeNull();
      expect(review.queryByText("Mainboard ID")).toBeNull();
      expect(review.queryAllByText("Stored credential")).toHaveLength(credentialRows);
      expect(review.queryAllByText("Configured")).toHaveLength(credentialRows);
    },
  );

  it("protects Flashforge credentials from delegated edits", () => {
    showSettings({ auth: memberSession() });
    expect(screen.getByLabelText(/^URL/)).toBeDisabled();
    expect(screen.getByLabelText("Printer serial")).toBeDisabled();
    expect(screen.getByLabelText(/^Check code/)).toBeDisabled();
    expect(screen.getByLabelText("Name")).toBeEnabled();
    expect(
      screen.getByText("Only a PrintStash administrator can change this connection."),
    ).toBeVisible();
  });

  describe("when the integration changes", () => {
    const klipper = aPrinter({ name: "Workshop" });
    const choice = () => screen.getByLabelText<HTMLSelectElement>(/^Integration/);
    const save = () => userEvent.click(screen.getByRole("button", { name: "Save changes" }));

    it("lists every Moonraker setup for a Klipper printer", () => {
      showSettings({}, klipper);

      expect(
        within(choice())
          .getAllByRole("option")
          .map(({ textContent }) => textContent),
      ).toEqual(
        PRINTER_SETUP_OPTIONS.filter(
          ({ value }) => setupProviderFields(value).provider === "moonraker",
        ).map(({ label }) => label),
      );
      expect(choice()).toHaveDisplayValue("Moonraker / Klipper");
      expect(screen.getByText("Print history is kept")).toBeVisible();
    });

    it("saves only the chosen setup", async () => {
      const { requestsWithMethod } = showSettings(
        {
          routes: {
            "PATCH /api/v1/printers/1": json({
              ...klipper,
              provider_variant: "creality_k2",
              edit_version: 2,
            }),
          },
        },
        klipper,
      );

      await userEvent.selectOptions(choice(), "Creality K2 family");
      expect(screen.getByText("Unsaved changes")).toBeVisible();
      await save();

      expect(await screen.findByText("Printer settings saved")).toBeVisible();
      expect(choice()).toHaveDisplayValue("Creality K2 family");
      expect(JSON.parse(requestsWithMethod("PATCH")[0]!.body)).toEqual({
        provider_variant: "creality_k2",
      });
    });

    it("clears the setup to go back to plain Klipper", async () => {
      const { requestsWithMethod } = showSettings(
        { routes: { "PATCH /api/v1/printers/1": json({ ...klipper, edit_version: 2 }) } },
        aPrinter({ name: "Workshop", provider_variant: "qidi" }),
      );

      await userEvent.selectOptions(choice(), "Moonraker / Klipper");
      await save();

      expect(await screen.findByText("Printer settings saved")).toBeVisible();
      expect(JSON.parse(requestsWithMethod("PATCH")[0]!.body)).toEqual({ provider_variant: null });
    });

    it("shows a stored generic setup as plain Klipper", () => {
      showSettings({}, aPrinter({ provider_variant: "generic" }));

      expect(choice()).toHaveDisplayValue("Moonraker / Klipper");
      expect(screen.queryByRole("button", { name: "Save changes" })).not.toBeInTheDocument();
    });

    it("locks the choice while the save is running", async () => {
      showSettings(
        { routes: { "PATCH /api/v1/printers/1": () => new Promise<Response>(() => {}) } },
        klipper,
      );

      await userEvent.selectOptions(choice(), "QIDI");
      await save();

      expect(await screen.findByText("Saving…")).toBeVisible();
      expect(choice()).toBeDisabled();
    });

    it("keeps the choice after a refusal over an open start", async () => {
      showSettings(
        {
          routes: {
            "PATCH /api/v1/printers/1": json({ detail: "printer_setup_start_open" }, 409),
          },
        },
        klipper,
      );

      await userEvent.selectOptions(choice(), "QIDI");
      await save();

      expect(
        await screen.findByText(
          "A print start on this printer is not settled yet. Wait for it or resolve it in the queue, then change the integration.",
          { selector: "p" },
        ),
      ).toBeVisible();
      expect(choice()).toHaveDisplayValue("QIDI");
      expect(screen.getByRole("button", { name: "Save changes" })).toBeEnabled();
    });

    it("leaves the choice to PrintStash administrators", () => {
      showSettings({ auth: memberSession() }, klipper);

      expect(choice()).toBeDisabled();
      expect(screen.getByText("Administrators only")).toBeVisible();
      expect(screen.getByLabelText("Name")).toBeEnabled();
    });

    it.each([
      { label: "a single setup", printer: aFlashforgePrinter() },
      {
        label: "setups with different protocols",
        printer: aPrinter({
          provider: "elegoo_centauri",
          provider_variant: "elegoo_centauri_carbon",
          elegoo_centauri_host: "192.168.1.60",
        }),
      },
    ])("offers no choice for a provider with $label", ({ printer }) => {
      showSettings({}, printer);

      expect(screen.queryByLabelText(/^Integration/)).toBeNull();
    });
  });

  it("identifies a missing Flashforge check code", () => {
    renderApp(
      <PrinterSettings
        printer={aFlashforgePrinter({ has_flashforge_check_code: false })}
        canEdit
      />,
      {
        routes: { "GET /api/v1/printer-profiles": json([]) },
      },
    );
    expect(screen.getByLabelText("Check code")).toHaveAttribute("placeholder", "Not configured");
    expect(screen.queryByText("Leave blank to keep current value")).toBeNull();
  });

  it("edits the Flashforge address without replacing the check code", async () => {
    const { requestsWithMethod } = showSettings();
    const user = userEvent.setup();
    const address = screen.getByLabelText(/^URL/);
    const serial = screen.getByLabelText("Printer serial");
    await user.clear(address);
    await user.type(address, "http://192.168.1.51:8898");
    await user.clear(serial);
    await user.type(serial, " TEST-5M ");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByText("Printer settings saved")).toBeVisible();
    const writes = requestsWithMethod("PATCH");
    expect(writes).toHaveLength(1);
    expect(JSON.parse(writes[0]!.body)).toEqual({
      flashforge_url: "http://192.168.1.51:8898",
      flashforge_serial: "TEST-5M",
    });
    expect(serial).toHaveValue("TEST-5M");
  });

  it("replaces only the Flashforge check code", async () => {
    const { requestsWithMethod } = showSettings();
    const code = screen.getByLabelText(/^Check code/);
    expect(code).toHaveAttribute("type", "password");
    expect(code).not.toBeRequired();
    await userEvent.type(code, "12345678");
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByText("Printer settings saved")).toBeVisible();
    expect(code).toHaveValue("");
    expect(JSON.parse(requestsWithMethod("PATCH")[0]!.body)).toEqual({
      flashforge_check_code: "12345678",
    });
  });

  it("rejects invalid Flashforge connection edits", async () => {
    const { requestsWithMethod } = showSettings();
    const address = screen.getByLabelText(/^URL/);
    const serial = screen.getByLabelText("Printer serial");
    const code = screen.getByLabelText(/^Check code/);
    fireEvent.input(address, { target: { value: "http://printer:65536" } });
    fireEvent.input(serial, { target: { value: " " } });
    fireEvent.input(code, { target: { value: " " } });
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(address).toHaveFocus();
    expect(address).toHaveValue("http://printer:65536");
    expect(serial).toHaveAttribute("aria-invalid", "true");
    expect(code).toHaveAttribute("aria-invalid", "true");
    expect(requestsWithMethod("PATCH")).toHaveLength(0);
  });

  it("reviews the latest Flashforge connection after a conflict", async () => {
    const { requestsWithMethod } = showSettings({
      routes: {
        "PATCH /api/v1/printers/1": json({ detail: "edit_conflict" }, 412),
        "GET /api/v1/printers/1": json(
          aFlashforgePrinter({
            flashforge_url: "http://192.168.1.52:8898",
            flashforge_serial: "TEST-5M-PRO",
            edit_version: 2,
          }),
        ),
      },
    });
    const code = screen.getByLabelText(/^Check code/);
    await userEvent.type(code, "12345678");
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await userEvent.click(await screen.findByRole("button", { name: "Review current settings" }));
    const review = within(screen.getByRole("status", { name: "Current printer settings" }));
    expect(await review.findByText("TEST-5M-PRO")).toBeVisible();
    expect(review.getByText("http://192.168.1.52:8898")).toBeVisible();
    expect(review.getByText("Configured")).toBeVisible();
    expect(review.queryByText("12345678")).toBeNull();
    expect(review.queryByText("Read the loaded filament from the printer")).toBeNull();
    expect(code).toHaveValue("12345678");
    await userEvent.click(review.getByRole("button", { name: "Use current values" }));
    expect(code).toHaveValue("");
    expect(screen.getByLabelText("Printer serial")).toHaveValue("TEST-5M-PRO");
    expect(requestsWithMethod("PATCH")).toHaveLength(1);
  });
});
