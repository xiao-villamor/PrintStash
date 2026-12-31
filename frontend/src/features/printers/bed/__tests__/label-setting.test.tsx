/** The label of a printer: made on purpose, printed alone, and ended when it was seen too much. */
import "@testing-library/jest-dom/vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { encode } from "uqr";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { BedLabel, BedLabelAccess } from "@/lib/api/bed-labels";
import { SUPPORTED_LOCALES } from "@/lib/locale";
import { json, renderApp, type RenderAppOptions } from "@/test-support/render";
import "../label-dialog";
import { BedLabelSetting } from "../label-setting";

const PRINTER = { id: 8, name: "Bench printer", operator_release_required: true };
const LABEL = "/api/v1/printers/8/bed-label";
const made = (
  path: string,
  access: BedLabelAccess = "label",
  photo_access: BedLabel["photo_access"] = "hidden",
) => json({ path, access, photo_access, created_at: "2026-12-29T10:00:00Z" } satisfies BedLabel);
const OPEN = { name: /^Anyone with the label/ };
const ACCOUNT = { name: /^Only people who sign in/ };

async function openDialog(routes: RenderAppOptions["routes"], options: RenderAppOptions = {}) {
  const view = renderApp(<BedLabelSetting printer={PRINTER} />, { ...options, routes });
  await userEvent.click(screen.getByRole("button"));
  return { ...view, dialog: await screen.findByRole("dialog") };
}

async function openLabel(options: RenderAppOptions = {}) {
  const view = await openDialog({ [`GET ${LABEL}`]: made("/bed/k3y") }, options);
  const code = await waitFor(() => within(screen.getByRole("dialog")).getByRole("img"));
  return { ...view, dialog: screen.getByRole("dialog"), code };
}

const press = (name: string) => userEvent.click(screen.getByRole("button", { name }));

describe("BedLabelSetting", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("says what the label is for", async () => {
    renderApp(<BedLabelSetting printer={PRINTER} />);

    expect(await screen.findByText(/scans the label with a phone/)).toBeVisible();
  });

  it.each([
    { left: "a label that still works", answer: made("/bed/k3y"), offered: 1 },
    { left: "no label", answer: json(null), offered: 0 },
  ])("a printer that stopped waiting with $left offers it $offered times", async (printer) => {
    const { requests } = renderApp(
      <BedLabelSetting printer={{ ...PRINTER, operator_release_required: false }} />,
      { routes: { [`GET ${LABEL}`]: printer.answer } },
    );
    await waitFor(() => expect(requests()).toHaveLength(1));

    await waitFor(() =>
      expect(screen.queryAllByRole("button", { name: "Bed label" })).toHaveLength(printer.offered),
    );
  });

  it("makes no label until somebody asks for it", async () => {
    const { requestsWithMethod, route } = await openDialog({ [`GET ${LABEL}`]: json(null) });
    const create = await screen.findByRole("button", { name: "Create label" });
    expect(screen.queryByRole("img")).toBeNull();
    expect(requestsWithMethod("POST")).toEqual([]);
    route({ [`POST ${LABEL}`]: made("/bed/f1rst") });

    await userEvent.click(create);

    expect(
      await within(screen.getByRole("dialog")).findByRole("img", {
        name: "QR code for Bench printer",
      }),
    ).toBeVisible();
    expect(screen.getByRole("button", { name: "Print" })).toBeEnabled();
  });

  it("draws the address of the label under the printer's name", async () => {
    const { dialog, code } = await openLabel();
    const url = `${window.location.origin}/bed/k3y`;

    expect(within(dialog).getByText("Bench printer")).toBeVisible();
    const dark = encode(url, { ecc: "M", border: 4 }).data.flat().filter(Boolean).length;
    expect(code.querySelector("path")?.getAttribute("d")?.match(/M/g)).toHaveLength(dark);
  });

  it("warns that a label made on this computer's own address opens nowhere else", async () => {
    const { dialog } = await openLabel();

    expect(within(dialog).getByRole("alert")).toHaveTextContent(/^Phones cannot open this address/);
  });

  it("prints from the browser", async () => {
    const print = vi.fn<() => void>();
    vi.stubGlobal("print", print);
    await openLabel();

    await press("Print");

    expect(print).toHaveBeenCalledTimes(1);
  });

  it("removes the printed copy when it closes", async () => {
    const { dialog } = await openLabel();
    expect(document.querySelectorAll(".bed-label")).toHaveLength(2);

    await userEvent.click(within(dialog).getAllByRole("button", { name: "Close" }).at(-1)!);

    await waitFor(() => expect(document.querySelector(".bed-label")).toBeNull());
  });

  it.each([
    { action: "New label", method: "POST", answer: made("/bed/n3w"), offers: "Print" },
    { action: "Remove label", method: "DELETE", answer: json(null), offers: "Create label" },
  ])("$action asks first, because the printed one stops working", async (step) => {
    const { requestsWithMethod, route } = await openLabel();
    route({ [`${step.method} ${LABEL}`]: step.answer });

    await press("Label options");
    await userEvent.click(screen.getByRole("menuitem", { name: step.action }));
    const question = await screen.findByRole("dialog", { name: /this label\?$/ });
    expect(question).toHaveTextContent("The label you already printed stops working.");
    expect(requestsWithMethod(step.method)).toEqual([]);
    await userEvent.click(within(question).getByRole("button", { name: step.action }));

    expect(await screen.findByRole("button", { name: step.offers })).toBeEnabled();
    expect(requestsWithMethod(step.method)).toHaveLength(1);
  });

  it.each([
    { choice: OPEN, access: "label" },
    { choice: ACCOUNT, access: "account" },
  ])("makes the label for whoever was chosen: $access", async ({ choice, access }) => {
    const { requestsWithMethod, route } = await openDialog({ [`GET ${LABEL}`]: json(null) });
    route({ [`POST ${LABEL}`]: made("/bed/f1rst") });

    await userEvent.click(await screen.findByRole("radio", choice));
    expect(requestsWithMethod("PATCH")).toEqual([]);
    await press("Create label");

    await waitFor(() =>
      expect(requestsWithMethod("POST")).toEqual([
        { method: "POST", url: LABEL, body: JSON.stringify({ access, photo_access: "hidden" }) },
      ]),
    );
  });

  it("changes photo visibility without replacing the label or its login rule", async () => {
    const { requestsWithMethod, route } = await openDialog({
      [`GET ${LABEL}`]: made("/bed/k3y", "account"),
    });
    expect(await screen.findByRole("radio", { name: "Hidden" })).toBeChecked();
    route({ [`PATCH ${LABEL}`]: made("/bed/k3y", "account", "label") });
    const share = screen.getByRole("radio", { name: "Anyone who can open this label" });
    await userEvent.click(share);
    await waitFor(() => expect(share).toBeEnabled());
    expect(share).toBeChecked();
    expect(screen.getByRole("radio", ACCOUNT)).toBeChecked();
    expect(requestsWithMethod("PATCH")).toEqual([
      {
        method: "PATCH",
        url: LABEL,
        body: JSON.stringify({ access: "account", photo_access: "label" }),
      },
    ]);
    expect(requestsWithMethod("POST")).toHaveLength(0);
  });

  it("asks for an account from now on without another label", async () => {
    const { requestsWithMethod, route, code } = await openLabel();
    expect(screen.getByRole("radio", OPEN)).toBeChecked();
    route({ [`PATCH ${LABEL}`]: made("/bed/k3y", "account") });

    await userEvent.click(screen.getByRole("radio", ACCOUNT));

    await waitFor(() => expect(screen.getByRole("radio", ACCOUNT)).toBeChecked());
    expect(requestsWithMethod("PATCH")).toEqual([
      {
        method: "PATCH",
        url: LABEL,
        body: JSON.stringify({ access: "account", photo_access: "hidden" }),
      },
    ]);
    expect(code).toBeVisible();
  });

  it("shows who may really use the label when the change is refused", async () => {
    const { route } = await openLabel();
    route({ [`PATCH ${LABEL}`]: json({ detail: "printer_permission_denied" }, 403) });

    await userEvent.click(screen.getByRole("radio", ACCOUNT));

    await waitFor(() => expect(screen.getAllByRole("alert")).toHaveLength(2));
    expect(screen.getByRole("radio", OPEN)).toBeChecked();
  });

  it("keeps who may use it when the label is replaced", async () => {
    const { requestsWithMethod, route } = await openDialog({
      [`GET ${LABEL}`]: made("/bed/k3y", "account"),
    });
    route({ [`POST ${LABEL}`]: made("/bed/n3w", "account") });

    await userEvent.click(await screen.findByRole("button", { name: "Label options" }));
    await userEvent.click(screen.getByRole("menuitem", { name: "New label" }));
    const question = await screen.findByRole("dialog", { name: "Replace this label?" });
    await userEvent.click(within(question).getByRole("button", { name: "New label" }));

    await waitFor(() =>
      expect(requestsWithMethod("POST").map(({ body }) => body)).toEqual([
        JSON.stringify({ access: "account", photo_access: "hidden" }),
      ]),
    );
  });

  it("offers to read the label again when it did not arrive", async () => {
    const { route } = await openDialog({ [`GET ${LABEL}`]: json({}, 503) });
    const retry = await screen.findByRole("button", { name: "Retry" });
    expect(screen.queryByRole("button", { name: "Create label" })).toBeNull();
    route({ [`GET ${LABEL}`]: made("/bed/k3y") });

    await userEvent.click(retry);

    await waitFor(() => expect(screen.getByRole("button", { name: "Print" })).toBeEnabled());
  });

  it("says why a label was not made", async () => {
    await openDialog({
      [`GET ${LABEL}`]: json(null),
      [`POST ${LABEL}`]: json({ detail: "printer_permission_denied" }, 403),
    });

    await userEvent.click(await screen.findByRole("button", { name: "Create label" }));

    expect(await screen.findByRole("alert")).toBeVisible();
    expect(screen.getByRole("button", { name: "Create label" })).toBeEnabled();
  });

  it.each(SUPPORTED_LOCALES)("names the printer on the label in %s", async (locale) => {
    const { code } = await openLabel({ locale });

    expect(code).toHaveAccessibleName(/Bench printer/);
  });
});
