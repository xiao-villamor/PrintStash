/**
 * What a person pastes in a slicer: an address that decides what the upload may do, and a
 * key with exactly the access that address needs.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { aApiKey } from "@/test-support/account";
import { aFlashforgePrinter, aPrinter, printerAccess } from "@/test-support/factories";
import { json, memberSession, type RouteTable } from "@/test-support/render";
import { IdleIntersectionObserver, renderSettings } from "@/test-support/settings";

const KEYS = "/api/v1/auth/api-keys";
const PRINTERS = "GET /api/v1/printers";
const MINTED = { ...aApiKey(), api_key: "ps_test_this-is-not-a-real-key" };

function renderCard(routes: RouteTable = {}) {
  return renderSettings({ at: "/settings?section=api", auth: memberSession(), routes });
}

const card = async () =>
  within(await screen.findByRole("group", { name: "Send from your slicer" }));

async function choosePrinter(name: string) {
  const shown = await card();
  await shown.findByRole("option", { name });
  await userEvent.selectOptions(shown.getByLabelText("Send to"), name);
  return shown;
}

beforeEach(() => vi.stubGlobal("IntersectionObserver", IdleIntersectionObserver));
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("SlicerCard", () => {
  it("copies the library address first", async () => {
    const user = userEvent.setup();
    renderCard();
    const shown = await card();

    await user.click(shown.getByRole("button", { name: "Copy slicer address" }));

    expect(await navigator.clipboard.readText()).toBe(`${window.location.origin}/slicer`);
  });

  it("downloads the OrcaSlicer plugin under the name every release keeps", async () => {
    renderCard();
    const shown = await card();

    const download = shown.getByRole("link", { name: "Download plugin" });

    expect(download).toHaveAttribute(
      "href",
      "https://github.com/xiao-villamor/PrintStash/releases/latest/download/PrintStash.whl",
    );
  });

  it("gives the address of the printer chosen", async () => {
    renderCard({ [PRINTERS]: () => json([aPrinter({ id: 7, name: "Voron" })]) });

    const shown = await choosePrinter("Voron");

    expect(shown.getByText(`${window.location.origin}/slicer/printers/7`)).toBeVisible();
  });

  it("starts on the printer whose page linked here", async () => {
    renderSettings({
      at: "/settings?section=api&printer=7",
      auth: memberSession(),
      routes: { [PRINTERS]: () => json([aPrinter({ id: 7, name: "Voron" })]) },
    });
    const shown = await card();
    await shown.findByRole("option", { name: "Voron" });

    expect(shown.getByLabelText("Send to")).toHaveValue("7");
  });

  it("offers only printers this account can queue prints for", async () => {
    renderCard({
      [PRINTERS]: () =>
        json([
          aPrinter({ id: 1, name: "Voron" }),
          aPrinter({ id: 2, name: "Watched", access: printerAccess({ can_print: false }) }),
          aFlashforgePrinter({ id: 3, name: "Monitor" }),
        ]),
    });
    const shown = await card();
    await shown.findByRole("option", { name: "Voron" });

    const names = shown.getAllByRole("option").map((option) => option.textContent);

    expect(names).toEqual(["Library only", "Voron"]);
  });

  it.each([
    { destination: "Library only", access: "library_upload" },
    { destination: "Voron", access: "slicer_print" },
  ])("creates a key with the access $destination needs", async ({ destination, access }) => {
    const app = renderCard({
      [PRINTERS]: () => json([aPrinter({ id: 7, name: "Voron" })]),
      [`POST ${KEYS}`]: () => json(MINTED),
    });
    const shown = await choosePrinter(destination);
    const create = shown.getByRole("button", { name: "Create slicer key" });
    await waitFor(() => expect(create).toBeEnabled());
    await userEvent.click(create);
    const dialog = within(await screen.findByRole("dialog", { name: "Create API key" }));

    await userEvent.click(dialog.getByRole("button", { name: "Create key" }));

    await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
    expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toEqual({
      name: "Slicer",
      access,
      expires_at: expect.any(String),
    });
  });

  it("leaves the ordinary key form alone after a cancelled slicer key", async () => {
    renderCard();
    const shown = await card();
    const create = shown.getByRole("button", { name: "Create slicer key" });
    await waitFor(() => expect(create).toBeEnabled());
    await userEvent.click(create);
    const slicer = within(await screen.findByRole("dialog", { name: "Create API key" }));
    await userEvent.click(slicer.getByRole("button", { name: "Cancel" }));

    await userEvent.click(screen.getByRole("button", { name: "Create key" }));

    const ordinary = within(await screen.findByRole("dialog", { name: "Create API key" }));
    expect(ordinary.getByLabelText("Name")).toHaveValue("");
  });

  it("keeps the library address when printers cannot be read", async () => {
    const app = renderCard({ [PRINTERS]: () => json({ detail: "unavailable" }, 503) });
    const shown = await card();
    const failure = await shown.findByRole("alert");
    expect(failure).toHaveTextContent("Could not load the printers.");
    expect(shown.getByText(`${window.location.origin}/slicer`)).toBeVisible();

    app.route({ [PRINTERS]: () => json([aPrinter({ name: "Voron" })]) });
    await userEvent.click(within(failure).getByRole("button", { name: "Retry" }));

    expect(await shown.findByRole("option", { name: "Voron" })).toBeInTheDocument();
  });
});
