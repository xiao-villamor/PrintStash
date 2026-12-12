/** The administrative tariff calendar publishes conditional revisions through the normal API client. */
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { TariffRevision, TariffSchedule } from "@/lib/api/energy-tariffs";
import { json, memberSession, renderApp } from "@/test-support/render";
import { EnergyTariffs } from "../index";

const path = "/api/v1/printers/7/energy-tariffs";
const original: TariffRevision = {
  kind: "calendar",
  version: 1,
  currency: "EUR",
  zone: "Europe/Madrid",
  effective_at: "2025-01-01T00:00:00Z",
  recorded_at: "2025-01-01T00:00:00Z",
  weekdays: Array.from({ length: 7 }, () => [
    { start_minute: 0, end_minute: 1440, rate_per_kwh: "0.250000" },
  ]),
  exceptions: [],
};
const scheduled: TariffRevision = {
  ...original,
  version: 2,
  effective_at: "2099-01-02T03:04:05.123456Z",
  currency: "JPY",
};
const empty = { latest_version: null, current: null, future: [], has_more: false };
const initial = { ...empty, latest_version: 1, current: original };
const get = `GET ${path}`;
const post = `POST ${path}`;

function tariffApp(read: TariffSchedule = initial) {
  return renderApp(<EnergyTariffs printerId={7} />, { routes: { [get]: json(read) } });
}

async function edit(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole("button", { name: "Revise calendar" }));
  return within(screen.getByRole("dialog"));
}

describe("electricity tariffs", () => {
  it("reads the revision timeline", async () => {
    const user = userEvent.setup();
    const app = tariffApp({ ...initial, latest_version: 3, future: [scheduled], has_more: true });
    const final = {
      kind: "disabled",
      version: 3,
      recorded_at: original.recorded_at,
      effective_at: "2099-01-03T03:00:00Z",
    } satisfies TariffRevision;
    app.route({
      [`${get}?after_version=2`]: json({ ...initial, latest_version: 3, future: [final] }),
    });

    expect(await screen.findByText("Revision 1 · EUR · Europe/Madrid")).toBeVisible();
    const future = screen.getByText("Scheduled revisions").closest<HTMLElement>('[role="group"]');
    if (!future) throw new Error("Missing scheduled revision disclosure");
    fireEvent.click(screen.getByText("Scheduled revisions"));
    await user.click(within(future).getByRole("button", { name: "View calendar" }));
    const dialog = within(screen.getByRole("dialog", { name: "View calendar" }));
    await user.click(dialog.getByText("Monday"));
    expect(await dialog.findByText("0.250000 / kWh")).toBeVisible();

    await user.click(dialog.getByRole("button", { name: "Revise calendar" }));
    const editor = within(screen.getByRole("dialog", { name: "Revise calendar" }));
    expect(editor.getByLabelText(/^Effective from/)).toHaveValue("2099-01-02T03:04:05.000");
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    await user.click(within(future).getByRole("button", { name: "Load more revisions" }));
    expect(await within(future).findByText("Revision 3 · Calendar disabled")).toBeVisible();
    expect(app.requestsWithMethod("GET").at(-1)?.url).toBe(`${path}?after_version=2`);
  });

  it("publishes the full calendar draft", async () => {
    const user = userEvent.setup();
    const app = tariffApp(empty);
    app.route({
      [post]: () => {
        app.route({ [get]: json(initial) });
        return json(original, 201);
      },
    });
    await user.click(await screen.findByRole("button", { name: "New calendar" }));
    const dialog = within(screen.getByRole("dialog", { name: "New calendar" }));
    fireEvent.change(dialog.getByLabelText("Currency code"), { target: { value: "eur" } });
    fireEvent.change(dialog.getByLabelText("Calendar time zone"), {
      target: { value: "Europe/Madrid" },
    });
    for (const value of ["0", "1", "2", "3", "4", "5", "6"]) {
      fireEvent.change(dialog.getByLabelText("Day of the week"), {
        target: { value: `week:${value}` },
      });
      fireEvent.change(dialog.getByLabelText("Price per kWh"), {
        target: { value: value === "0" ? "0,123456" : "0" },
      });
    }
    await user.selectOptions(dialog.getByLabelText("Day of the week"), "week:0");
    await user.click(dialog.getByRole("button", { name: "Add period" }));
    const period = within(dialog.getByRole("group", { name: "Period 1" }));
    fireEvent.change(period.getByLabelText("End (local time)"), { target: { value: "08:15" } });
    const second = within(dialog.getByRole("group", { name: "Period 2" }));
    expect(second.getByLabelText("Start (local time)")).toHaveValue("08:15");
    fireEvent.change(second.getByLabelText("Price per kWh"), { target: { value: "0,00" } });
    await user.click(dialog.getByRole("button", { name: "Add exception" }));
    fireEvent.change(dialog.getByLabelText("Exception date"), { target: { value: "2027-01-01" } });
    fireEvent.change(dialog.getByLabelText("Price per kWh"), { target: { value: ",075" } });
    await user.click(dialog.getByRole("button", { name: "Save revision" }));

    expect(await screen.findByText("Revision 1 saved.")).toBeVisible();
    expect(app.requestsWithMethod("POST")).toHaveLength(1);
    expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toEqual({
      kind: "calendar",
      previous_version: null,
      effective_at: null,
      currency: "EUR",
      zone: "Europe/Madrid",
      weekdays: [
        [
          { start_minute: 0, end_minute: 495, rate_per_kwh: "0.123456" },
          { start_minute: 495, end_minute: 1440, rate_per_kwh: "0.00" },
        ],
        ...Array.from({ length: 6 }, () => [
          { start_minute: 0, end_minute: 1440, rate_per_kwh: "0" },
        ]),
      ],
      exceptions: [
        {
          day: "2027-01-01",
          bands: [{ start_minute: 0, end_minute: 1440, rate_per_kwh: "0.075" }],
        },
      ],
    });
    expect(app.requestsWithMethod("GET").length).toBeGreaterThan(1);
    expect(await screen.findByText("Revision 1 · EUR · Europe/Madrid")).toBeVisible();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("retains the original effective instant when revising a future calendar", async () => {
    const user = userEvent.setup();
    const app = tariffApp({ ...initial, latest_version: 2, future: [scheduled] });
    app.route({ [post]: json({ ...scheduled, version: 3 }, 201) });
    const future = await screen.findByText("Scheduled revisions");
    fireEvent.click(future);
    const disclosure = future.closest<HTMLElement>('[role="group"]');
    if (!disclosure) throw new Error("Missing scheduled revision disclosure");
    fireEvent.click(within(disclosure).getByRole("button", { name: "View calendar" }));
    fireEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "Revise calendar" }),
    );
    await user.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "Save revision" }),
    );

    expect(await screen.findByText("Revision 3 saved.")).toBeVisible();
    expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toMatchObject({
      kind: "calendar",
      previous_version: 2,
      effective_at: scheduled.effective_at,
      currency: "JPY",
    });
  });

  it("schedules deactivation", async () => {
    const user = userEvent.setup();
    const app = tariffApp();
    const disabled: TariffRevision = {
      kind: "disabled",
      version: 2,
      recorded_at: original.recorded_at,
      effective_at: "2099-03-01T08:30:12Z",
    };
    app.route({
      [post]: () => {
        app.route({ [get]: json({ ...initial, latest_version: 2, future: [disabled] }) });
        return json(disabled, 201);
      },
    });
    await user.click(await screen.findByRole("button", { name: "Disable calendar" }));
    const dialog = within(screen.getByRole("dialog"));
    fireEvent.change(dialog.getByLabelText(/^Effective from/), {
      target: { value: "2099-03-01T08:30:12" },
    });
    await user.click(dialog.getByRole("button", { name: "Schedule deactivation" }));

    fireEvent.click(await screen.findByText("Scheduled revisions"));
    expect(screen.getByText("Revision 2 · Calendar disabled")).toBeVisible();
    expect(screen.getByText("Revision 1 · EUR · Europe/Madrid")).toBeVisible();
    expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toEqual({
      kind: "disabled",
      previous_version: 1,
      effective_at: "2099-03-01T08:30:12.000Z",
    });
  });

  it("rejects an incomplete day", async () => {
    const user = userEvent.setup();
    const app = tariffApp();
    const dialog = await edit(user);
    await user.click(dialog.getByRole("button", { name: "Add period" }));
    const first = within(dialog.getByRole("group", { name: "Period 1" }));
    await user.clear(first.getByLabelText("End (local time)"));
    await user.type(first.getByLabelText("End (local time)"), "24:00");
    await user.selectOptions(dialog.getByLabelText("Day of the week"), "week:3");
    await user.click(dialog.getByRole("button", { name: "Save revision" }));

    const error = dialog.getByRole("alert");
    expect(error).toHaveTextContent("Check the period boundaries and prices for Monday.");
    expect(error).toHaveFocus();
    expect(dialog.getByLabelText("Day of the week")).toHaveValue("week:0");
    expect(app.requestsWithMethod("POST")).toEqual([]);
  });

  it("preserves a draft on a version conflict", async () => {
    const user = userEvent.setup();
    const app = tariffApp();
    const dialog = await edit(user);
    const rate = dialog.getByLabelText("Price per kWh");
    await user.clear(rate);
    await user.type(rate, "0,270000");
    app.route({
      [post]: () => json({ detail: "energy_tariff_changed" }, 409),
      [get]: json({ ...initial, latest_version: 2, future: [scheduled] }),
    });
    await user.click(dialog.getByRole("button", { name: "Save revision" }));
    expect(await dialog.findByRole("alert")).toHaveTextContent("Your draft is preserved.");
    expect(dialog.getByRole("button", { name: "Save revision" })).toBeDisabled();

    await user.click(dialog.getByRole("button", { name: "Review latest revision" }));
    expect(await dialog.findByText("Revision 2 · JPY · Europe/Madrid")).toBeVisible();
    expect(rate).toHaveValue("0,270000");
    expect(dialog.getByRole("button", { name: "Save revision" })).toBeDisabled();
    await user.click(dialog.getByRole("button", { name: "Use revision 2 as the edit base" }));
    app.route({ [post]: json({ ...original, version: 3 }, 201) });
    await user.click(dialog.getByRole("button", { name: "Save revision" }));
    expect(await screen.findByText("Revision 3 saved.")).toBeVisible();
    expect(
      app.requestsWithMethod("POST").map(({ body }) => JSON.parse(body).previous_version),
    ).toEqual([1, 2]);
  });

  it("requires reconciliation when a save could not be confirmed", async () => {
    const user = userEvent.setup();
    const app = tariffApp();
    const dialog = await edit(user);
    app.route({ [post]: json({ detail: "server_error" }, 503) });
    await user.click(dialog.getByRole("button", { name: "Save revision" }));

    expect(await dialog.findByRole("alert")).toHaveTextContent("The save could not be confirmed.");
    expect(dialog.getByRole("button", { name: "Save revision" })).toBeDisabled();
    await user.click(dialog.getByRole("button", { name: "Review latest revision" }));
    expect(
      await dialog.findByRole("button", { name: "Use revision 1 as the edit base" }),
    ).toBeEnabled();
    expect(app.requestsWithMethod("POST")).toHaveLength(1);
  });

  it.each(["read", "write"])("hides protected data when %s access is denied", async (operation) => {
    const user = userEvent.setup();
    const app = tariffApp();
    const dialog = await edit(user);
    const denied = json({ detail: "forbidden" }, 403);
    if (operation === "read") {
      app.route({ [get]: denied });
      await act(() => app.client.invalidateQueries({ queryKey: ["energy-tariffs"] }));
    } else {
      app.route({ [post]: denied });
      await user.click(dialog.getByRole("button", { name: "Save revision" }));
    }

    expect(await screen.findByRole("alert")).toHaveTextContent("no longer accessible");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.queryByDisplayValue("Europe/Madrid")).not.toBeInTheDocument();
    expect(screen.queryByText("Revision 1 · EUR · Europe/Madrid")).not.toBeInTheDocument();
  });

  it("skips the administrative endpoint for members", () => {
    const app = renderApp(<EnergyTariffs printerId={7} />, { auth: memberSession() });
    expect(app.requests()).toEqual([]);
    expect(screen.queryByText("Electricity tariff")).not.toBeInTheDocument();
  });

  it("applies the next effective revision from the server", async () => {
    vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
    try {
      const due = { ...scheduled, effective_at: new Date(Date.now() + 500).toISOString() };
      const app = renderApp(<EnergyTariffs printerId={7} />, {
        routes: {
          [get]: () =>
            json(
              Date.now() >= Date.parse(due.effective_at)
                ? { ...empty, latest_version: 2, current: due }
                : { ...initial, latest_version: 2, future: [due] },
            ),
        },
      });
      const current = "Revision 1 · EUR · Europe/Madrid";
      expect(await screen.findByText(current)).toBeVisible();
      expect(screen.getByText("Scheduled revisions")).toBeVisible();
      expect(screen.getByText("Revision 2 · JPY · Europe/Madrid")).not.toBeVisible();
      await act(() => vi.advanceTimersByTimeAsync(500));
      await waitFor(() => expect(screen.queryByText(current)).not.toBeInTheDocument());
      expect(screen.getByText("Revision 2 · JPY · Europe/Madrid")).toBeVisible();
      expect(screen.queryByText("Scheduled revisions")).not.toBeInTheDocument();
      expect(app.requestsWithMethod("GET")).toHaveLength(2);
    } finally {
      vi.useRealTimers();
    }
  });
});
