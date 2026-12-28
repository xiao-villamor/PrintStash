/**
 * The start choice offers cheap electricity only when the server can work it out,
 * and always says that nobody may be there when a scheduled print starts.
 */
import "@testing-library/jest-dom/vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it } from "vitest";
import { QueueStartField } from "@/features/printers/start-field";
import {
  newStartDraft,
  startTime,
  useStartSchedule,
  type StartTarget,
} from "@/features/printers/start-schedule";
import { json, renderApp, type RouteTable } from "@/test-support/render";
import type { CheapestStart } from "@/types";

const PREVIEW = "GET /api/v1/fleet/cheapest-start";
const TARGET: StartTarget = {
  fileId: 7,
  plateIndex: 2,
  strategy: "manual",
  printerId: 8,
  targetGroup: null,
};
const CHEAPEST = "When electricity is cheapest";

function Composer({ target }: { target: StartTarget | null }) {
  const [draft, setDraft] = useState(newStartDraft);
  const schedule = useStartSchedule({ draft, target });
  return (
    <form aria-label="composer">
      <QueueStartField draft={draft} schedule={schedule} onChange={setDraft} />
      <div data-testid="request">{JSON.stringify(schedule.request)}</div>
    </form>
  );
}

function show(answer: CheapestStart | null, target: StartTarget | null = TARGET) {
  const routes: RouteTable = answer ? { [PREVIEW]: json(answer) } : {};
  return renderApp(<Composer target={target} />, { routes });
}

const refused = (reason: Extract<CheapestStart, { status: "unavailable" }>["reason"]) =>
  ({ status: "unavailable", reason }) as const;
const request = () => JSON.parse(screen.getByTestId("request").textContent ?? "null");

describe("QueueStartField", () => {
  it("starts as soon as possible without a warning", async () => {
    show(refused("cheapest_start_no_tariff"));

    expect(screen.getByRole("radio", { name: "As soon as possible" })).toBeChecked();
    expect(screen.queryByText(/Nobody may be there/)).not.toBeInTheDocument();
  });

  it("warns that nobody may be there at a chosen time", async () => {
    show(refused("cheapest_start_no_tariff"));
    await userEvent.click(screen.getByRole("radio", { name: "At a time" }));

    expect(screen.getByLabelText("Start at")).toBeVisible();
    expect(
      screen.getByText("Nobody may be there when it starts, so leave the bed clear."),
    ).toBeVisible();
  });

  it("names the problem beside a past time", async () => {
    show(refused("cheapest_start_no_tariff"));
    await userEvent.click(screen.getByRole("radio", { name: "At a time" }));
    fireEvent.change(screen.getByLabelText("Start at"), { target: { value: "2020-01-01T00:00" } });

    expect(screen.getByRole("alert")).toHaveTextContent("Choose a time in the future.");
    expect(screen.getByLabelText("Start at")).toHaveAttribute("aria-invalid", "true");
    expect(request()).toBeNull();
  });

  it("shows the cheapest start before a chosen latest time", async () => {
    const at = new Date(Date.now() + 5 * 3_600_000);
    const app = show({
      status: "available",
      start_at: at.toISOString(),
      saving_percent: 40,
      saving_amount: null,
      currency: "EUR",
    });
    await waitFor(() => expect(screen.getByRole("radio", { name: CHEAPEST })).toBeEnabled());
    await userEvent.click(screen.getByRole("radio", { name: CHEAPEST }));

    expect(
      await screen.findByText(`Starts ${startTime(at)}, 40% cheaper than starting now`),
    ).toBeVisible();
    expect(screen.getByLabelText("Start no later than")).toBeVisible();
    expect(screen.getByText(/Nobody may be there/)).toBeVisible();
    const query = new URL(app.requestsWithMethod("GET").at(-1)?.url ?? "", "http://x").searchParams;
    expect(Object.fromEntries(query)).toEqual({
      file_id: "7",
      plate_index: "2",
      printer_id: "8",
      strategy: "manual",
      latest_start_at: request().latest_start_at,
    });
  });

  it.each([
    ["cheapest_start_no_tariff", "No cheapest start: this printer has no electricity tariff."],
    ["cheapest_start_fixed_tariff", "No cheapest start: the electricity price does not change."],
    ["cheapest_start_no_estimate", "No cheapest start: this file has no estimated print time."],
    ["cheapest_start_needs_printer", "Choose a printer to find the cheapest start."],
  ] as const)("hides the cheapest choice for %s", async (reason, text) => {
    show(refused(reason));

    expect(await screen.findByText(text)).toBeVisible();
    expect(screen.queryByRole("radio", { name: CHEAPEST })).not.toBeInTheDocument();
  });

  it("hides the cheapest choice when prices cannot be read", async () => {
    show(null);

    expect(await screen.findByText("Could not check electricity prices.")).toBeVisible();
    expect(screen.queryByRole("radio", { name: CHEAPEST })).not.toBeInTheDocument();
  });

  it("asks for no price before there is a file to print", async () => {
    const app = show(null, null);

    expect(app.requests()).toEqual([]);
    expect(screen.queryByRole("radio", { name: CHEAPEST })).not.toBeInTheDocument();
  });

  it("refuses the cheapest choice once the destination stops offering it", async () => {
    let answer: CheapestStart = {
      status: "available",
      start_at: new Date(Date.now() + 3_600_000).toISOString(),
      saving_percent: null,
      saving_amount: null,
      currency: "EUR",
    };
    renderApp(<Composer target={TARGET} />, { routes: { [PREVIEW]: () => json(answer) } });
    await waitFor(() => expect(screen.getByRole("radio", { name: CHEAPEST })).toBeEnabled());
    await userEvent.click(screen.getByRole("radio", { name: CHEAPEST }));
    answer = refused("cheapest_start_fixed_tariff");
    fireEvent.change(screen.getByLabelText("Start no later than"), {
      target: { value: newStartDraft(new Date(Date.now() + 86_400_000)).latest },
    });

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "No cheapest start: the electricity price does not change.",
    );
    expect(request()).toBeNull();
  });
});
