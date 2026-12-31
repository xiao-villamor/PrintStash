/** The facts about a machine are at hand, and its identity only for who manages it. */
import "@testing-library/jest-dom/vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { ThisPrinter } from "@/features/printers/observed";
import { aPrinter, printerAccess } from "@/test-support/factories";
import { renderApp } from "@/test-support/render";

const bambu = aPrinter({
  id: 3,
  provider: "bambu_lan",
  bambu_host: "192.0.2.10",
  bambu_serial: "00M00A000000000",
});

describe("ThisPrinter", () => {
  it("gathers what the printer reports about itself", async () => {
    renderApp(
      <ThisPrinter
        printer={bambu}
        snapshot={{ device: { firmware: "01.08.02.00", wifi_dbm: -54, developer_mode: "on" } }}
      />,
    );
    const section = within(await screen.findByRole("region", { name: "This printer" }));
    expect(section.getByText("01.08.02.00")).toBeVisible();
    expect(section.getByText("Strong · -54 dBm")).toBeVisible();
    expect(section.getByText("On")).toBeVisible();
  });

  it("says that without Developer Mode it cannot control prints", async () => {
    renderApp(<ThisPrinter printer={bambu} snapshot={{ device: { developer_mode: "off" } }} />);
    expect(await screen.findByText("Off: no control over prints")).toBeVisible();
  });

  it("copies the serial number", async () => {
    const user = userEvent.setup();
    renderApp(<ThisPrinter printer={bambu} snapshot={{}} />);
    await user.click(await screen.findByRole("button", { name: "Copy Serial number" }));
    await waitFor(async () => expect(await navigator.clipboard.readText()).toBe("00M00A000000000"));
  });

  it("says that a fact was not reported instead of guessing it", async () => {
    renderApp(<ThisPrinter printer={bambu} snapshot={{}} />);
    expect(await screen.findAllByText("Not reported")).toHaveLength(3);
  });

  it("keeps the serial number from someone who does not manage the printer", async () => {
    const viewer = { ...bambu, access: printerAccess({ role: "view", can_admin: false }) };
    renderApp(<ThisPrinter printer={viewer} snapshot={{ device: { firmware: "01.08.02.00" } }} />);
    expect(await screen.findByText("01.08.02.00")).toBeVisible();
    expect(screen.queryByText("00M00A000000000")).not.toBeInTheDocument();
    expect(screen.queryByText("192.0.2.10")).not.toBeInTheDocument();
  });
});
