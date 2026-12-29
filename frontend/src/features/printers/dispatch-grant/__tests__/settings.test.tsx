/**
 * The switch that lets PrintStash send to a printer it only watched. Turning it on is a
 * decision about a machine that heats and moves, so it is confirmed with the address and
 * with what has been tried, and it never looks available to somebody who cannot change it.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import type { ActionEvidence, DispatchGrant } from "@/lib/api/dispatch-grant";
import { json, memberSession, renderApp, type RenderAppOptions } from "@/test-support/render";
import { PrinterDispatchGrantSettings } from "..";

const PATH = "/api/v1/printers/4/dispatch-grant";
const ADDRESS = "http://forge.local:8898";
const UNTRIED: ActionEvidence[] = [
  { action: "live_status", level: "emulator_only" },
  { action: "start", level: "emulator_only" },
  { action: "cancel", level: "emulator_only" },
];
const off: DispatchGrant = {
  state: "off",
  address: ADDRESS,
  machines: ["Flashforge Adventurer 5M", "Flashforge Adventurer 5M Pro"],
  evidence: UNTRIED,
};
const granted: DispatchGrant = { ...off, state: "granted" };

function show(grant: DispatchGrant, options: RenderAppOptions = {}) {
  return renderApp(
    <PrinterDispatchGrantSettings printer={{ id: 4, name: "Forge", provider: "flashforge" }} />,
    { ...options, routes: { [`GET ${PATH}`]: () => json(grant), ...options.routes } },
  );
}

const permission = () =>
  screen.findByRole("switch", { name: "Allow PrintStash to send and control" });

async function confirm() {
  await userEvent.click(await permission());
  await userEvent.click(await screen.findByRole("button", { name: "Allow" }));
}

describe("PrinterDispatchGrantSettings", () => {
  it("allows the address it showed after a confirmation", async () => {
    let current = off;
    const app = show(off, {
      routes: {
        [`GET ${PATH}`]: () => json(current),
        [`PUT ${PATH}`]: () => {
          current = granted;
          return json(current);
        },
      },
    });

    await userEvent.click(await permission());

    const dialog = await screen.findByRole("dialog", {
      name: "Allow PrintStash to print on Forge?",
    });
    expect(dialog).toHaveTextContent(ADDRESS);
    expect(dialog).toHaveTextContent("This has not been tried on a printer");
    expect(app.requestsWithMethod("PUT")).toHaveLength(0);
    await userEvent.click(within(dialog).getByRole("button", { name: "Allow" }));

    await waitFor(async () => expect(await permission()).toBeChecked());
    expect(JSON.parse(app.requestsWithMethod("PUT")[0]!.body)).toEqual({ address: ADDRESS });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("changes nothing when the confirmation is cancelled", async () => {
    const app = show(off);

    await userEvent.click(await permission());
    await userEvent.click(await screen.findByRole("button", { name: "Cancel" }));

    expect(await permission()).not.toBeChecked();
    expect(app.requestsWithMethod("PUT")).toHaveLength(0);
  });

  it("turns off without asking", async () => {
    let current = granted;
    const app = show(granted, {
      routes: {
        [`GET ${PATH}`]: () => json(current),
        [`DELETE ${PATH}`]: () => {
          current = off;
          return json(current);
        },
      },
    });

    await userEvent.click(await permission());

    await waitFor(async () => expect(await permission()).not.toBeChecked());
    expect(app.requestsWithMethod("DELETE")).toHaveLength(1);
  });

  it.each([
    {
      code: "dispatch_model_unsupported",
      status: 409,
      copy: "PrintStash can only read this model, not send to it.",
    },
    {
      code: "dispatch_model_unknown",
      status: 409,
      copy: "The printer did not report a model PrintStash can send to.",
    },
    {
      code: "provider_authentication_failed",
      status: 502,
      copy: "The printer refused the saved password or key. Enter the current one in the printer settings.",
    },
  ])("explains $code", async ({ code, status, copy }) => {
    show(off, { routes: { [`PUT ${PATH}`]: json({ detail: code }, status) } });

    await confirm();

    expect(await screen.findByRole("alert")).toHaveTextContent(copy);
    expect(await permission()).not.toBeChecked();
  });

  it("asks for it again after the connection changed", async () => {
    show({ ...off, state: "connection_changed" });

    expect(await screen.findByText(/The address or credential changed/)).toBeVisible();
    expect(await permission()).not.toBeChecked();
    expect(await permission()).toBeEnabled();
  });

  it("shows a permission that comes from the server", async () => {
    show({ ...off, state: "enabled_by_server" });

    expect(await permission()).toBeChecked();
    expect(await permission()).toBeDisabled();
    expect(
      screen.getByText("Enabled by the server, in VAULT_NATIVE_PRINTER_QUEUES."),
    ).toBeVisible();
  });

  it("sends UltiMaker to the server pairing", async () => {
    show({ ...off, state: "needs_server" });

    expect(await permission()).toBeDisabled();
    expect(await permission()).not.toBeChecked();
    expect(screen.getByRole("link", { name: "Read how" })).toHaveAttribute(
      "href",
      expect.stringContaining("provider-support.md#native-lan-queues"),
    );
  });

  it("waits for a complete connection", async () => {
    show({ ...off, address: null });

    expect(await permission()).toBeDisabled();
    expect(screen.getByText("Complete the connection first.")).toBeVisible();
  });

  it("tells a printer's administrator who can change it", async () => {
    show(granted, { auth: memberSession() });

    expect(await permission()).toBeDisabled();
    expect(await permission()).toBeChecked();
    expect(screen.getByText("Only a PrintStash administrator can change this.")).toBeVisible();
  });

  it("names the machines it works with", async () => {
    show(off);

    expect(
      await screen.findByText(
        "Works with Flashforge Adventurer 5M and Flashforge Adventurer 5M Pro. Other models stay read-only.",
      ),
    ).toBeVisible();
    expect(screen.getByText("Not tried on a printer yet, only with a simulator.")).toBeVisible();
  });

  it("separates actions tried on a printer from the rest", async () => {
    show({
      ...off,
      evidence: [
        { action: "live_status", level: "hardware_validated" },
        { action: "start", level: "user_report" },
        { action: "pause", level: "emulator_only" },
        { action: "cancel", level: "emulator_only" },
      ],
    });

    expect(await screen.findByText("Tried only with a simulator: pause, cancel.")).toBeVisible();
    expect(screen.getByText("Reported to work by a user: start.")).toBeVisible();
    expect(screen.getByText("Checked on a printer: status.")).toBeVisible();
    await userEvent.click(await permission());
    expect(await screen.findByRole("dialog")).not.toHaveTextContent("simulator");
  });

  it("offers a retry when it cannot be read", async () => {
    let fails = true;
    show(off, {
      routes: { [`GET ${PATH}`]: () => (fails ? json({ detail: "boom" }, 400) : json(off)) },
    });

    const retry = await screen.findByRole("button", { name: "Retry" });
    fails = false;
    await userEvent.click(retry);

    expect(await permission()).toBeVisible();
  });
});
