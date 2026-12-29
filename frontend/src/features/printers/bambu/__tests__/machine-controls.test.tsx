/** Light and speed say what the printer shows, and why they cannot be changed. */
import "@testing-library/jest-dom/vitest";
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import MachineControls from "@/features/printers/bambu/machine-controls";
import type { RunPrinterCommand } from "@/features/printers/controls";
import { aPrinter, printerAccess } from "@/test-support/factories";
import { json, renderApp } from "@/test-support/render";
import type { PrinterRead, PrinterSnapshot } from "@/types";

const printer = aPrinter({ id: 3, provider: "bambu_lan" });
const printing: PrinterSnapshot = {
  print_stats: { state: "printing" },
  device: {
    developer_mode: "on",
    lights: [{ light: "chamber", on: false }],
    speed_profile: "standard",
  },
};

function show(
  over: { snapshot?: PrinterSnapshot; live?: boolean; busy?: boolean; printer?: PrinterRead } = {},
) {
  const run = vi.fn<RunPrinterCommand>(async (_key, command) => command());
  const app = renderApp(
    <MachineControls
      printer={printer}
      snapshot={printing}
      live
      busy={false}
      pending={null}
      receipts={{}}
      run={run}
      {...over}
    />,
    { routes: { "POST /api/v1/printers/3": json({ ok: true }) } },
  );
  return { ...app, run };
}

describe("MachineControls", () => {
  it("turns the light on", async () => {
    const { requestsWithMethod } = show();
    await userEvent.click(await screen.findByRole("switch", { name: "Chamber light" }));
    expect(requestsWithMethod("POST")).toEqual([
      expect.objectContaining({
        url: "/api/v1/printers/3/light",
        body: JSON.stringify({ light: "chamber", on: true }),
      }),
    ]);
  });

  it("changes the speed of the print", async () => {
    const { requestsWithMethod } = show();
    await userEvent.selectOptions(
      await screen.findByRole("combobox", { name: "Print speed" }),
      "Sport",
    );
    expect(requestsWithMethod("POST")).toEqual([
      expect.objectContaining({
        url: "/api/v1/printers/3/speed-profile",
        body: JSON.stringify({ profile: "sport" }),
      }),
    ]);
  });

  it("explains that the speed belongs to a running print", async () => {
    show({ snapshot: { ...printing, print_stats: { state: "standby" } } });
    expect(await screen.findByRole("combobox", { name: "Print speed" })).toBeDisabled();
    expect(screen.getByRole("switch", { name: "Chamber light" })).toBeEnabled();
    expect(screen.getByText("The speed can be changed while the printer prints.")).toBeVisible();
  });

  it("switches the second light of a printer that has two", async () => {
    const lights = [
      { light: "chamber", on: true },
      { light: "chamber_2", on: false },
    ] as const;
    const { requestsWithMethod } = show({
      snapshot: { ...printing, device: { ...printing.device, lights: [...lights] } },
    });
    await userEvent.click(await screen.findByRole("switch", { name: "Second chamber light" }));
    expect(screen.getByRole("switch", { name: "Chamber light" })).toBeChecked();
    expect(requestsWithMethod("POST")).toEqual([
      expect.objectContaining({ body: JSON.stringify({ light: "chamber_2", on: true }) }),
    ]);
  });

  it("keeps the light without Developer Mode and closes the speed", async () => {
    show({ snapshot: { ...printing, device: { ...printing.device, developer_mode: "off" } } });
    expect(await screen.findByRole("switch", { name: "Chamber light" })).toBeEnabled();
    expect(screen.getByRole("combobox", { name: "Print speed" })).toBeDisabled();
    expect(
      screen.getByText("Turn on Developer Mode on the printer to change the speed."),
    ).toBeVisible();
  });

  it("waits while the state of the printer is unknown", async () => {
    show({ snapshot: { device: printing.device } });
    expect(await screen.findByRole("switch", { name: "Chamber light" })).toBeDisabled();
    expect(screen.getByText("Waiting for the printer to report its state.")).toBeVisible();
  });

  it("takes no second command before the first has its answer", async () => {
    show({ busy: true });
    expect(await screen.findByRole("switch", { name: "Chamber light" })).toBeDisabled();
    expect(screen.getByRole("combobox", { name: "Print speed" })).toBeDisabled();
  });

  it("only shows the values to someone who may not control the printer", async () => {
    show({ printer: { ...printer, access: printerAccess({ role: "view", can_control: false }) } });
    expect(await screen.findByRole("switch", { name: "Chamber light" })).toBeDisabled();
    expect(screen.getByRole("combobox", { name: "Print speed" })).toHaveValue("standard");
  });

  it("leaves out a light the printer does not report", async () => {
    show({ snapshot: { ...printing, device: { speed_profile: "silent" } } });
    expect(await screen.findByRole("combobox", { name: "Print speed" })).toHaveValue("silent");
    expect(screen.queryByRole("switch", { name: "Chamber light" })).not.toBeInTheDocument();
  });
});
