/** The sidebar filter offers only printers the reader may print on, and applies whole limits. */
import "@testing-library/jest-dom/vitest";
import { useState } from "react";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { aPrinter, printerAccess } from "@/test-support/factories";
import { json, memberSession, renderApp } from "@/test-support/render";
import type { ReadyFilter } from "@/types/ready-filter";
import { LibraryReadyFilter } from "../library-ready-filter";

function renderFilter(initial: ReadyFilter | null) {
  const onChange = vi.fn<(value: ReadyFilter | null) => void>();
  function Harness() {
    const [value, setValue] = useState(initial);
    return (
      <LibraryReadyFilter
        value={value}
        onChange={(next) => {
          onChange(next);
          setValue(next);
        }}
      />
    );
  }
  const app = renderApp(<Harness />, {
    auth: memberSession(),
    routes: {
      "GET /api/v1/printers": json([
        aPrinter({ id: 4, name: "Voron" }),
        aPrinter({ id: 5, name: "Look only", access: printerAccess({ can_print: false }) }),
      ]),
    },
  });
  return { app, onChange };
}
const ANY = { printer_id: null, within_s: null };

describe("LibraryReadyFilter", () => {
  it("asks for no printers while it is off", () => {
    const { app } = renderFilter(null);
    expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
    expect(app.requests()).toEqual([]);
  });

  it("turns on for any available printer", async () => {
    const { onChange } = renderFilter(null);
    await userEvent.click(screen.getByRole("button", { name: "Ready to print" }));
    expect(onChange).toHaveBeenLastCalledWith(ANY);
    expect(screen.getByRole("combobox", { name: "Printer" })).toHaveDisplayValue("Any available");
  });

  it("turns off from the same button", async () => {
    const { onChange } = renderFilter(ANY);
    await userEvent.click(screen.getByRole("button", { name: "Ready to print", pressed: true }));
    expect(onChange).toHaveBeenLastCalledWith(null);
  });

  it("offers only printers the reader may print on", async () => {
    const { onChange } = renderFilter(ANY);
    await screen.findByRole("option", { name: "Voron" });
    expect(screen.queryByRole("option", { name: "Look only" })).not.toBeInTheDocument();
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Printer" }), "Voron");
    expect(onChange).toHaveBeenLastCalledWith({ printer_id: 4, within_s: null });
  });

  it("names a chosen printer that is no longer offered", async () => {
    renderFilter({ printer_id: 99, within_s: null });
    await waitFor(() =>
      expect(screen.getByRole("combobox", { name: "Printer" })).toHaveDisplayValue(
        "Unavailable printer",
      ),
    );
  });

  it("applies a limit offered by name", async () => {
    const { onChange } = renderFilter(ANY);
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Done within" }), "3 h");
    expect(onChange).toHaveBeenLastCalledWith({ printer_id: null, within_s: 10800 });
  });

  it("applies typed hours only when they are entered", async () => {
    const { onChange } = renderFilter(ANY);
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Done within" }), "Custom");
    const hours = screen.getByRole("textbox", { name: "Hours" });
    expect(hours).toHaveFocus();
    await userEvent.type(hours, "12,5");
    expect(onChange).not.toHaveBeenCalled();
    await userEvent.keyboard("{Enter}");
    expect(onChange).toHaveBeenLastCalledWith({ printer_id: null, within_s: 45000 });
    expect(screen.getByRole("combobox", { name: "Done within" })).toHaveDisplayValue("Custom");
  });

  it("explains hours it cannot use", async () => {
    const { onChange } = renderFilter({ printer_id: null, within_s: 18000 });
    const hours = screen.getByRole("textbox", { name: "Hours" });
    expect(hours).toHaveValue("5");
    await userEvent.clear(hours);
    await userEvent.type(hours, "soon{Enter}");
    expect(screen.getByRole("alert")).toHaveTextContent("Enter a number of hours.");
    expect(onChange).not.toHaveBeenCalled();
  });
});
