/** The label of a printer: opened from its settings, drawn for its address and printed alone. */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { encode } from "uqr";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SUPPORTED_LOCALES } from "@/lib/locale";
import { renderApp, type RenderAppOptions } from "@/test-support/render";
import { BedLabelSetting } from "../label-setting";

const PRINTER = { id: 8, name: "Bench printer" };

async function openLabel(options: RenderAppOptions = {}) {
  const view = renderApp(<BedLabelSetting printer={PRINTER} />, options);
  await userEvent.click(screen.getByRole("button"));
  const code = await waitFor(() => within(screen.getByRole("dialog")).getByRole("img"));
  const dialog = screen.getByRole("dialog");
  return { ...view, dialog, code };
}

describe("BedLabelSetting", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("says what the label is for", async () => {
    renderApp(<BedLabelSetting printer={PRINTER} />);

    expect(await screen.findByText(/scan the label with a phone/)).toBeVisible();
  });

  it("shows the code of the printer's bed screen under its name", async () => {
    const { dialog, code } = await openLabel();
    const url = `${window.location.origin}/printers/8/bed`;

    expect(within(dialog).getByText("Bench printer")).toBeVisible();
    expect(within(dialog).getByText(url)).toBeVisible();
    const dark = encode(url, { ecc: "M", border: 4 }).data.flat().filter(Boolean).length;
    expect(code.querySelector("path")?.getAttribute("d")?.match(/M/g)).toHaveLength(dark);
  });

  it("warns that a label made on this computer's own address opens nowhere else", async () => {
    const { dialog } = await openLabel();

    expect(within(dialog).getByRole("alert")).toHaveTextContent(/only works on this computer/);
  });

  it("prints from the browser", async () => {
    const print = vi.fn<() => void>();
    vi.stubGlobal("print", print);
    const { dialog } = await openLabel();

    await userEvent.click(within(dialog).getByRole("button", { name: "Print" }));

    expect(print).toHaveBeenCalledTimes(1);
  });

  it("removes the printed copy when it closes", async () => {
    const { dialog } = await openLabel();
    expect(screen.getAllByRole("img", { hidden: true })).toHaveLength(2);

    await userEvent.click(within(dialog).getAllByRole("button", { name: "Close" }).at(-1)!);

    await waitFor(() => expect(screen.queryByRole("img", { hidden: true })).toBeNull());
  });

  it.each(SUPPORTED_LOCALES)("names the printer on the label in %s", async (locale) => {
    const { code } = await openLabel({ locale });

    expect(code).toHaveAccessibleName(/Bench printer/);
  });
});
