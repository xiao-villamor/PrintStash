/**
 * A person at the machine acts on this screen with the part in hand. It may offer the
 * confirmation only for a bed that waits, and never claim one that did not happen.
 */
import "@testing-library/jest-dom/vitest";
import { onlineManager } from "@tanstack/react-query";
import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { aFleetRow, aPrinter, aPrintJob, printerAccess } from "@/test-support/factories";
import { json, memberSession, renderApp, type RouteTable } from "@/test-support/render";
import type { FleetSummary, PrinterRead, PrintJobRead } from "@/types";
import { BedScreen } from "../screen";

const PRINTER = aPrinter({ id: 8, name: "Bench printer", operator_release_required: true });
const DETAIL = "GET /api/v1/printers/8";
const QUEUE = "GET /api/v1/fleet/queue";
const SUMMARY = "GET /api/v1/fleet/summary";
const DECISION = "/operator-decision";
const RELEASED = JSON.stringify({ action: "release" });
const CONFIRM = { name: "The bed is clear" };

const plate = aPrintJob({
  id: 5,
  printer_id: 8,
  display_name: "Bracket",
  state: "completed",
  operator_gate_state: "pending",
});
const following = aPrintJob({ id: 9, printer_id: 8, display_name: "Hinge" });
const FOLLOWING = { next_job_id: 9, next_job_name: "Hinge" };

type Workshop = {
  jobs?: PrintJobRead[];
  row?: Partial<FleetSummary["printers"][number]>;
  printer?: Partial<PrinterRead>;
};

function reads({ jobs = [], row = {}, printer = {} }: Workshop): RouteTable {
  const board = {
    total_printers: 1,
    queued_jobs: 0,
    active_jobs: 0,
    draining_printers: 0,
    maintenance_printers: 0,
    attention_jobs: 0,
    printers: [aFleetRow({ printer_id: 8, name: PRINTER.name, ...row })],
  } satisfies FleetSummary;
  return {
    [DETAIL]: json({ ...PRINTER, ...printer }),
    [QUEUE]: json(jobs),
    [SUMMARY]: json(board),
  };
}

function openScreen(workshop: Workshop, routes: RouteTable = {}) {
  return renderApp(<BedScreen printerId={8} />, {
    auth: memberSession(),
    routes: { ...reads(workshop), ...routes },
  });
}

const release = (id: number) => `POST /api/v1/fleet/queue/${id}${DECISION}`;
const refused = (code: string, status = 409) => json({ detail: code }, status);

const finds = (...texts: (string | RegExp)[]) =>
  Promise.all(texts.map((text) => screen.findByText(text)));

describe("BedScreen", () => {
  afterEach(() => {
    onlineManager.setOnline(true);
    vi.unstubAllGlobals();
  });

  it("changes nothing by being opened", async () => {
    const { requests } = openScreen({ jobs: [plate, following], row: FOLLOWING });
    await screen.findByRole("button", CONFIRM);

    expect(requests().every(({ method }) => method === "GET")).toBe(true);
  });

  it("shows the print on the bed with the one that starts next", async () => {
    openScreen({ jobs: [plate, following], row: FOLLOWING });

    for (const line of await finds(
      "Bench printer",
      "Bracket",
      "Finished",
      "Hinge",
      "Starts once the bed is confirmed.",
    ))
      expect(line).toBeVisible();
  });

  it.each([
    { label: "failed", job: { state: "failed" as const, error: "heater" }, text: "Failed" },
    { label: "cancelled", job: { state: "cancelled" as const }, text: "Cancelled" },
    {
      label: "vanished",
      job: { state: "failed" as const, error: "provider_job_disappeared" },
      text: "Ended, result unknown",
    },
  ])("says how a $label print ended", async ({ job, text }) => {
    openScreen({ jobs: [{ ...plate, ...job }] });

    for (const line of await finds(text)) expect(line).toBeVisible();
  });

  it("confirms the bed of the print it shows", async () => {
    const { requestsWithMethod, route } = openScreen({ jobs: [plate, following], row: FOLLOWING });
    const confirm = await screen.findByRole("button", CONFIRM);
    route({ [release(5)]: json(plate), ...reads({ jobs: [following], row: FOLLOWING }) });

    await userEvent.click(confirm);

    for (const line of await finds(
      "Bed confirmed",
      "Hinge",
      "Starts as soon as the printer is ready.",
    ))
      expect(line).toBeVisible();
    expect(screen.queryByRole("button", CONFIRM)).toBeNull();
    expect(requestsWithMethod("POST")).toEqual([
      { method: "POST", url: `/api/v1/fleet/queue/5${DECISION}`, body: RELEASED },
    ]);
  });

  it("follows the next print once it starts", async () => {
    const { route } = openScreen({ jobs: [plate, following], row: FOLLOWING });
    const confirm = await screen.findByRole("button", CONFIRM);
    const started = { status: "printing", current_job_id: 9, current_job_name: "Hinge" };
    route({ [release(5)]: json(plate), ...reads({ row: started }) });

    await userEvent.click(confirm);

    for (const line of await finds(
      "Bed confirmed",
      "Printing now",
      "Hinge",
      "No print is assigned to this printer.",
    ))
      expect(line).toBeVisible();
  });

  it("confirms every print left on the bed with one press", async () => {
    const older = { ...plate, id: 4, display_name: "Clip" };
    const { requestsWithMethod, route } = openScreen({ jobs: [plate, older] });
    const confirm = await screen.findByRole("button", CONFIRM);
    for (const line of await finds("Bracket", "Clip")) expect(line).toBeVisible();
    route({ [release(5)]: json(plate), [release(4)]: json(older), ...reads({}) });

    await userEvent.click(confirm);

    for (const line of await finds("Bed confirmed")) expect(line).toBeVisible();
    expect(requestsWithMethod("POST").map(({ url }) => url)).toEqual([
      `/api/v1/fleet/queue/5${DECISION}`,
      `/api/v1/fleet/queue/4${DECISION}`,
    ]);
  });

  it("does not claim a bed that another phone confirmed first", async () => {
    const { route } = openScreen({ jobs: [plate] });
    const confirm = await screen.findByRole("button", CONFIRM);
    route({ [release(5)]: refused("operator_decision_not_pending"), ...reads({}) });

    await userEvent.click(confirm);

    for (const line of await finds("Someone already took care of this bed"))
      expect(line).toBeVisible();
    expect(screen.queryByText("Bed confirmed")).toBeNull();
    expect(screen.queryByRole("button", CONFIRM)).toBeNull();
  });

  it("asks again when a newer print ended behind an old screen", async () => {
    const newer = { ...plate, id: 6, display_name: "Knob" };
    const { requestsWithMethod, route } = openScreen({ jobs: [plate] });
    const confirm = await screen.findByRole("button", CONFIRM);
    route({ [release(5)]: refused("operator_decision_not_pending"), ...reads({ jobs: [newer] }) });

    await userEvent.click(confirm);

    for (const line of await finds("Knob", /^Someone already took care of that print\./))
      expect(line).toBeVisible();
    expect(screen.getByRole("button", CONFIRM)).toBeEnabled();
    expect(requestsWithMethod("POST").map(({ url }) => url)).toEqual([
      `/api/v1/fleet/queue/5${DECISION}`,
    ]);
  });

  it("follows a bed that another phone confirms while it is open", async () => {
    const { route } = openScreen({ jobs: [plate] });
    await screen.findByRole("button", CONFIRM);

    route(reads({}));

    expect(
      await screen.findByText("This printer is not waiting for anyone.", {}, { timeout: 5_000 }),
    ).toBeVisible();
    expect(screen.queryByRole("button", CONFIRM)).toBeNull();
  });

  it("keeps the button when PrintStash does not answer the confirmation", async () => {
    openScreen(
      { jobs: [plate] },
      { [release(5)]: () => Promise.reject(new TypeError("Failed to fetch")) },
    );

    await userEvent.click(await screen.findByRole("button", CONFIRM));

    expect(await screen.findByRole("alert")).toHaveTextContent("PrintStash did not answer.");
    expect(screen.getByRole("button", CONFIRM)).toBeEnabled();
    expect(screen.queryByText("Bed confirmed")).toBeNull();
  });

  it("shows an account that may only look who has to confirm", async () => {
    const access = printerAccess({
      role: "view",
      can_print: false,
      can_control: false,
      can_admin: false,
    });
    openScreen({ jobs: [plate], printer: { access } });

    for (const line of await finds("Bracket", /^Your account cannot confirm this bed\./))
      expect(line).toBeVisible();
    expect(screen.queryByRole("button", CONFIRM)).toBeNull();
  });

  it.each([
    { status: "printing", left: 80, texts: ["Printing now", /1h 20m/] },
    { status: "paused", left: null, texts: ["Paused"] },
    { status: "offline", left: null, texts: [/^The printer is not answering/] },
  ])("offers no confirmation while a print is $status", async ({ status, left, texts }) => {
    openScreen({
      jobs: [plate],
      row: { status, current_job_id: 6, current_job_name: "Knob", remaining_minutes: left },
    });

    for (const line of await finds(
      "Knob",
      ...texts,
      "You can confirm the bed when this print ends.",
    ))
      expect(line).toBeVisible();
    expect(screen.queryByRole("button", CONFIRM)).toBeNull();
  });

  it.each([
    { asks: true, text: "Starts once the bed is confirmed." },
    { asks: false, text: "Starts as soon as the printer is ready." },
  ])("tells during a print what the next one waits for: $text", async ({ asks, text }) => {
    openScreen({
      printer: { operator_release_required: asks },
      jobs: [following],
      row: { ...FOLLOWING, status: "printing", current_job_id: 6, current_job_name: "Knob" },
    });

    for (const line of await finds("Knob", "Hinge", text)) expect(line).toBeVisible();
  });

  it("says that nothing waits", async () => {
    openScreen({});

    for (const line of await finds("Nothing to confirm", "This printer is not waiting for anyone."))
      expect(line).toBeVisible();
    expect(screen.queryByRole("button", CONFIRM)).toBeNull();
  });

  it("says that the printer does not ask", async () => {
    openScreen({ printer: { operator_release_required: false } });

    for (const line of await finds("This printer starts the next print without asking."))
      expect(line).toBeVisible();
    expect(screen.queryByRole("button", CONFIRM)).toBeNull();
  });

  it.each([
    { row: { drain_mode: true }, job: {}, text: "New prints are paused on this printer." },
    { row: { maintenance: true }, job: {}, text: /^The printer is in maintenance/ },
    { row: { status: "offline" }, job: {}, text: "Starts when the printer is back online." },
    { row: { status: "error" }, job: {}, text: /clears the error on the printer\.$/ },
    { row: {}, job: { hold_reason: "feed_slot_empty" }, text: "An assigned feed is empty." },
    { row: { next_start_at: "2999-06-15T12:00:00Z" }, job: {}, text: /^Starts Jun 15/ },
    { row: {}, job: { blocked_reason: "kept_for_scheduled_print" }, text: /another print/i },
  ])("promises no start that something else holds back: $text", async ({ row, job, text }) => {
    openScreen({ jobs: [plate, { ...following, ...job }], row: { ...FOLLOWING, ...row } });

    for (const line of await finds(text)) expect(line).toBeVisible();
    expect(screen.queryByText("Starts once the bed is confirmed.")).toBeNull();
    expect(screen.getByRole("button", CONFIRM)).toBeEnabled();
  });

  it.each([
    { status: 403, code: "printer_permission_denied", title: "You cannot see this printer" },
    {
      status: 404,
      code: "printer_not_found",
      title: "This printer is no longer in PrintStash",
    },
  ])("explains a printer that answers $status", async ({ status, code, title }) => {
    openScreen({ jobs: [plate] }, { [DETAIL]: refused(code, status) });

    expect(await screen.findByRole("heading", { name: title })).toBeVisible();
    expect(screen.getByRole("link", { name: "Go to PrintStash" })).toHaveAttribute("href", "/");
    expect(screen.queryByRole("button", CONFIRM)).toBeNull();
  });

  it("withdraws the button when a read fails", async () => {
    const { route } = openScreen({ jobs: [plate] }, { [QUEUE]: json({}, 503) });
    expect(
      await screen.findByRole("heading", { name: "No connection to PrintStash" }),
    ).toBeVisible();
    expect(screen.queryByRole("button", CONFIRM)).toBeNull();

    route(reads({ jobs: [plate] }));
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));

    expect(await screen.findByRole("button", CONFIRM)).toBeEnabled();
  });

  it("withdraws the button while the phone is offline", async () => {
    openScreen({ jobs: [plate] });
    await screen.findByRole("button", CONFIRM);

    act(() => onlineManager.setOnline(false));
    expect(screen.getByRole("heading", { name: "No connection to PrintStash" })).toBeVisible();
    expect(screen.queryByRole("button", CONFIRM)).toBeNull();

    act(() => onlineManager.setOnline(true));
    await waitFor(() => expect(screen.getByRole("button", CONFIRM)).toBeEnabled());
  });
});
