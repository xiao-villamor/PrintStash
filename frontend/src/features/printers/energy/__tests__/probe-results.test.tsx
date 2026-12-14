/**
 * A successful explicit probe still requires the operator to identify the
 * outlet, and a confirmed assignment refreshes the fleet cards that show it.
 */
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { json, renderApp } from "@/test-support/render";
import { queryKeys } from "@/lib/query-client";
import { BindingEvidence } from "../probe-results";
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
