/**
 * A successful explicit probe still requires the operator to identify the
 * outlet, and a confirmed assignment refreshes the fleet cards that show it.
 */
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { json, renderApp } from "@/test-support/render";
import { queryKeys } from "@/lib/query-client";
import { BindingEvidence, SensorDiscovery } from "../probe-results";
import type { ProbeRead } from "@/lib/api/energy";

describe("binding evidence", () => {
  it("requires explicit confirmation of the displayed sample", async () => {
    const probeId = "460277d9-60c7-41de-aa68-e15d6d900b2c";
    const expires = new Date(Date.now() + 300_000).toISOString();
    const probe = { probe_id: probeId, job_id: "synthetic", expires_at: expires };
    const close = vi.fn<() => void>();
    const edit = vi.fn<() => void>();
    const evidence: ProbeRead = {
      probe_id: probeId,
      expires_at: expires,
      health: "connected",
      bindable: true,
      error_code: null,
      sensors: [
        {
          entity_id: "sensor.plug_energy",
          name: null,
          quantity: "energy",
          value: 0,
          unit: "Wh",
          observed_at: "2026-01-01T10:00:00Z",
          verified_time: false,
        },
      ],
    };
    const binding = "/api/v1/printers/3/energy-binding";
    const app = renderApp(
      <BindingEvidence
        scope="fixture"
        connection={4}
        printer={3}
        previousId={null}
        probe={probe}
        estimated={false}
        close={close}
        edit={edit}
      />,
      {
        routes: {
          [`GET /api/v1/energy/connections/4/sensors?probe_id=${probeId}`]: () => json(evidence),
          [`PUT ${binding}`]: () => json({ id: 7 }),
        },
      },
    );
    expect(await screen.findByText(/0 kWh · Source unit Wh/)).toBeVisible();
    expect(screen.getByText(/Reading age unverified/)).toBeVisible();
    const save = screen.getByRole("button", { name: "Confirm assignment" });
    expect(save).toBeDisabled();
    expect(app.requestsWithMethod("PUT")).toEqual([]);
    fireEvent.click(screen.getByRole("checkbox", { name: /I verified this reading/ }));
    fireEvent.click(save);
    await waitFor(() => expect(close).toHaveBeenCalledOnce());
    expect(app.requestsWithMethod("PUT")).toEqual([
      {
        method: "PUT",
        url: binding,
        body: JSON.stringify({ probe_id: probeId, previous_id: null, immediate: false }),
      },
    ]);
  });

  it("refreshes the fleet cards once the outlet is assigned", async () => {
    const probeId = "460277d9-60c7-41de-aa68-e15d6d900b2c";
    const expires = new Date(Date.now() + 300_000).toISOString();
    const probe = { probe_id: probeId, job_id: "synthetic", expires_at: expires };
    const close = vi.fn<() => void>();
    const evidence: ProbeRead = {
      probe_id: probeId,
      expires_at: expires,
      health: "connected",
      bindable: true,
      error_code: null,
      sensors: [
        {
          entity_id: "switch:0",
          name: null,
          quantity: "power",
          value: 12,
          unit: "W",
          observed_at: "2026-01-01T10:00:00Z",
          verified_time: false,
        },
      ],
    };
    const app = renderApp(
      <BindingEvidence
        scope="fixture"
        connection={4}
        printer={3}
        previousId={null}
        probe={probe}
        estimated
        close={close}
        edit={vi.fn<() => void>()}
      />,
      {
        routes: {
          [`GET /api/v1/energy/connections/4/sensors?probe_id=${probeId}`]: () => json(evidence),
          ["PUT /api/v1/printers/3/energy-binding"]: () => json({ id: 7 }),
        },
      },
    );
    app.client.setQueryData(queryKeys.fleetSummary, { printers: [] });
    fireEvent.click(await screen.findByRole("checkbox", { name: /I verified this reading/ }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm assignment" }));

    await waitFor(() => expect(close).toHaveBeenCalledOnce());
    expect(app.client.getQueryState(queryKeys.fleetSummary)?.isInvalidated).toBe(true);
  });
});

describe("sensor discovery", () => {
  const probeId = "5f1c2d8e-0b7a-4c55-9d1e-3a6b7c8d9e0f";
  const sensorsPath = `GET /api/v1/energy/connections/4/sensors?probe_id=${probeId}`;
  const counter: ProbeRead["sensors"][number] = {
    entity_id: "sensor.plug_energy",
    name: "Workshop counter",
    quantity: "energy",
    value: 0,
    unit: "Wh",
    observed_at: "2026-01-01T10:00:00Z",
    verified_time: true,
  };
  const unnamed: ProbeRead["sensors"][number] = {
    ...counter,
    entity_id: "sensor.dryer_power",
    name: null,
    quantity: "power",
    unit: "W",
  };

  function discover(answer: () => Response, minutes = 5) {
    const expires = new Date(Date.now() + minutes * 60_000).toISOString();
    const select = vi.fn<(sensor: ProbeRead["sensors"][number]) => void>();
    const app = renderApp(
      <SensorDiscovery
        scope="fixture"
        connection={4}
        probe={{ probe_id: probeId, job_id: "synthetic", expires_at: expires }}
        select={select}
      />,
      { routes: { [sensorsPath]: answer } },
    );
    return { app, select, expires };
  }

  function found(sensors: ProbeRead["sensors"]): ProbeRead {
    return {
      probe_id: probeId,
      expires_at: new Date(Date.now() + 300_000).toISOString(),
      health: "connected",
      bindable: true,
      error_code: null,
      sensors,
    };
  }

  it("filters sensors by name or entity", async () => {
    const { select } = discover(() => json(found([counter, unnamed])));
    const filter = await screen.findByRole("searchbox", { name: "Filter sensors" });
    fireEvent.change(filter, { target: { value: "counter" } });
    expect(screen.queryByRole("button", { name: /sensor.dryer_power/ })).toBeNull();
    fireEvent.change(filter, { target: { value: "dryer" } });
    fireEvent.click(screen.getByRole("button", { name: /sensor.dryer_power/ }));
    expect(select).toHaveBeenCalledWith(unnamed);
    fireEvent.change(filter, { target: { value: "nothing" } });
    expect(screen.getByText("No eligible sensors match.")).toBeVisible();
  });

  it("says when the meter has no eligible sensors", async () => {
    discover(() => json(found([])));
    expect(await screen.findByText("No eligible sensors match.")).toBeVisible();
    expect(screen.queryByRole("searchbox")).toBeNull();
  });

  it("retries a sensor read that failed", async () => {
    const { app } = discover(() => json({ detail: "energy_unreachable" }, 502));
    const retry = await screen.findByRole("button", { name: "Retry" });
    app.route({ [sensorsPath]: () => json(found([counter])) });
    fireEvent.click(retry);
    expect(await screen.findByRole("button", { name: /Workshop counter/ })).toBeVisible();
  });

  it("stops at an expired search", () => {
    const { app } = discover(() => json(found([counter])), -1);
    expect(screen.getByRole("status")).toHaveTextContent("The test expired. Run a fresh test.");
    expect(app.requests()).toEqual([]);
  });
});

describe("binding evidence without readings", () => {
  const probeId = "0d9c8b7a-6f5e-4d3c-2b1a-0f9e8d7c6b5a";
  const sensorsPath = `GET /api/v1/energy/connections/4/sensors?probe_id=${probeId}`;

  function evidence(answer: () => Response) {
    const expires = new Date(Date.now() + 300_000).toISOString();
    return renderApp(
      <BindingEvidence
        scope="fixture"
        connection={4}
        printer={3}
        previousId={null}
        probe={{ probe_id: probeId, job_id: "synthetic", expires_at: expires }}
        estimated={false}
        close={vi.fn<() => void>()}
        edit={vi.fn<() => void>()}
      />,
      { routes: { [sensorsPath]: answer } },
    );
  }

  it("says when the test returned no readings", async () => {
    evidence(() =>
      json({
        probe_id: probeId,
        expires_at: new Date(Date.now() + 300_000).toISOString(),
        health: "connected",
        bindable: false,
        error_code: null,
        sensors: [],
      }),
    );
    expect(await screen.findByText("No readings available.")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Confirm assignment" })).toBeNull();
  });

  it("offers a retry when the test result cannot be read", async () => {
    evidence(() => json({ detail: "energy_unreachable" }, 502));
    expect(await screen.findByRole("button", { name: "Retry" })).toBeVisible();
  });
});
