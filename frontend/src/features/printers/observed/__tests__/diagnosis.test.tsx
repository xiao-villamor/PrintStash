/** Every failed check comes with what to do, and the report leaves only when someone asks. */
import "@testing-library/jest-dom/vitest";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import {
  DiagnosticReport,
  PrinterMessageLog,
  remedy,
} from "@/features/printers/observed/diagnosis";
import { json, renderApp } from "@/test-support/render";
import type { PrinterMessage } from "@/types/printers";

const REPORT = "GET /api/v1/printers/3/diagnostic-report";
const MESSAGES = "GET /api/v1/printers/3/messages";
const report = { format: "printstash-printer-report-1", provider: "bambu_lan" };

function message(over: Partial<PrinterMessage> = {}): PrinterMessage {
  return {
    at: "2026-01-01T04:30:00Z",
    kind: "message",
    content: { print: { command: "push_status" } },
    withheld: 0,
    problem: null,
    ...over,
  };
}

async function openMessages(answer: { heard_here: boolean; messages: PrinterMessage[] }) {
  const app = renderApp(<PrinterMessageLog printerId={3} provider="bambu_lan" />, {
    routes: { [MESSAGES]: json(answer) },
  });
  await userEvent.click(await screen.findByRole("button", { name: "Show messages" }));
  return app;
}

describe("remedy", () => {
  it("sends the owner of a Bambu printer to its access code", () => {
    expect(remedy("provider_authentication_failed", "bambu_lan")).toBe("remedy.bambu_access_code");
  });

  it("speaks of a password or key for other printers", () => {
    expect(remedy("provider_authentication_failed", "octoprint")).toBe(
      "remedy.provider_authentication_failed",
    );
  });

  it.each(["toString", "provider_new_failure"])("asks for a report for %s", (code) => {
    expect(remedy(code, "bambu_lan")).toBe("remedy.other");
  });
});

describe("DiagnosticReport", () => {
  it("copies the report exactly as it is shown", async () => {
    const user = userEvent.setup();
    renderApp(<DiagnosticReport printerId={3} />, { routes: { [REPORT]: json(report) } });
    await user.click(await screen.findByRole("button", { name: "Create report" }));
    await user.click(await screen.findByRole("button", { name: "Copy report" }));
    const shown = screen.getByText(/printstash-printer-report-1/).textContent;
    await waitFor(async () => expect(await navigator.clipboard.readText()).toBe(shown));
  });

  it("asks for no report until someone wants one", async () => {
    const app = renderApp(<DiagnosticReport printerId={3} />, {
      routes: { [REPORT]: json(report) },
    });
    await screen.findByRole("button", { name: "Create report" });
    expect(app.requestsWithMethod("GET")).toEqual([]);
  });

  it("asks only once when the report fails", async () => {
    const app = renderApp(<DiagnosticReport printerId={3} />, {
      routes: { [REPORT]: json({ detail: "printer_not_found" }, 404) },
    });
    await userEvent.click(await screen.findByRole("button", { name: "Create report" }));
    expect(await screen.findByRole("alert")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Copy report" })).not.toBeInTheDocument();
    expect(app.requestsWithMethod("GET")).toHaveLength(1);
  });
});

describe("PrinterMessageLog", () => {
  it("lists the newest message first", async () => {
    await openMessages({
      heard_here: true,
      messages: [message({ content: { order: "old" } }), message({ content: { order: "new" } })],
    });
    const rows = await screen.findAllByRole("listitem");
    expect(rows.map((row) => row.querySelector("code")?.textContent)).toEqual([
      '{"order":"new"}',
      '{"order":"old"}',
    ]);
  });

  it("tells how many values were left out", async () => {
    await openMessages({ heard_here: true, messages: [message({ withheld: 4 })] });
    expect(await screen.findByText("Values left out: 4")).toBeVisible();
  });

  it("explains a connection problem among the messages", async () => {
    await openMessages({
      heard_here: true,
      messages: [message({ kind: "problem", content: null, problem: "bambu_serial_mismatch" })],
    });
    expect(await screen.findByText(/Another printer answers at this address/)).toBeVisible();
  });

  it("reads nothing before it is opened", async () => {
    const app = renderApp(<PrinterMessageLog printerId={3} provider="bambu_lan" />);
    await screen.findByRole("button", { name: "Show messages" });
    expect(app.requestsWithMethod("GET")).toEqual([]);
  });

  it("says that a silent printer sent nothing", async () => {
    await openMessages({ heard_here: true, messages: [] });
    expect(await screen.findByText(/has not sent anything/)).toBeVisible();
  });

  it("says when another process has the messages", async () => {
    await openMessages({ heard_here: false, messages: [] });
    expect(await screen.findByText(/Another PrintStash process/)).toBeVisible();
  });
});
