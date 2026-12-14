/** The reading table retains source values, explicit zero and separate counter intervals. */
import { fireEvent, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { MeterPoint } from "@/lib/api/energy";
import { renderApp } from "@/test-support/render";
import { MeterHistory } from "../meter-history";
import { valueScale, withGaps } from "../presentation";

const sample: MeterPoint = {
  binding_id: 2,
  quantity: "energy",
  value: 0,
  epoch: 1,
  verified_time: false,
  observed_at: "2026-01-01T10:02:00Z",
};

describe("meter history", () => {
  it("keeps zero distinct from a missing measurement", () => {
    renderApp(
      <MeterHistory
        hours={24}
        end={Date.parse("2026-01-01T10:03:00Z")}
        points={[sample]}
        truncated={false}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "View reading table" }));
    const table = screen.getByRole("table");
    expect(within(table).getByText("0.000 kWh")).toBeInTheDocument();
    expect(screen.getByText("No readings available.")).toBeVisible();
  });

  it("labels each measurement segment in the table", () => {
    renderApp(
      <MeterHistory
        hours={24}
        end={Date.parse("2026-01-01T10:03:00Z")}
        truncated
        points={[
          {
            ...sample,
            binding_id: 1,
            epoch: 0,
            value: 1_000_000,
            observed_at: "2026-01-01T10:00:00Z",
          },
          { ...sample, epoch: 0, value: 2_000_000, observed_at: "2026-01-01T10:01:00Z" },
          sample,
        ]}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "View reading table" }));
    const table = screen.getByRole("table");
    expect(within(table).getAllByRole("row", { hidden: true })).toHaveLength(4);
    expect(within(table).getByText("Assignment 1 · Epoch 0")).toBeInTheDocument();
    expect(within(table).getByText("Assignment 2 · Epoch 0")).toBeInTheDocument();
    expect(within(table).getByText("Assignment 2 · Epoch 1")).toBeInTheDocument();
  });

  it("reads an untimed reading at plug precision, marked as received", () => {
    renderApp(
      <MeterHistory
        hours={24}
        end={Date.parse("2026-01-01T10:03:00Z")}
        truncated={false}
        points={[
          { ...sample, quantity: "power", value: 9_312, observed_at: "2026-01-01T10:02:00Z" },
          { ...sample, value: 48_315_586 },
        ]}
      />,
    );
    // The hidden reading table repeats each value; the readout is the visible copy.
    expect(screen.getAllByText("9.3 W").filter((node) => !node.closest("[hidden]"))).toHaveLength(
      1,
    );
    expect(
      screen.getAllByText("48.316 kWh").filter((node) => !node.closest("[hidden]")),
    ).toHaveLength(1);
    expect(screen.getAllByText(/^Received /)).toHaveLength(2);
    // Nothing has a measured time, so the history is the table, not an empty chart.
    expect(screen.getByText(/does not report when it took each reading/)).toBeVisible();
    expect(screen.queryByRole("figure")).not.toBeInTheDocument();
  });

  it("charts readings with a measured time", () => {
    renderApp(
      <MeterHistory
        hours={24}
        end={Date.parse("2026-01-01T10:03:00Z")}
        truncated={false}
        points={[
          { ...sample, quantity: "power", value: 9_000, verified_time: true },
          {
            ...sample,
            quantity: "power",
            value: 10_000,
            verified_time: true,
            observed_at: "2026-01-01T10:02:30Z",
          },
        ]}
      />,
    );
    expect(screen.getByRole("figure", { name: "Power" })).toBeInTheDocument();
    expect(screen.getByText(/^Measured /)).toBeVisible();
    expect(screen.queryByText(/does not report when it took each reading/)).not.toBeInTheDocument();
  });

  it("explains a quantity without measured times beside one that charts", () => {
    renderApp(
      <MeterHistory
        hours={24}
        end={Date.parse("2026-01-01T10:03:00Z")}
        truncated={false}
        points={[
          { ...sample, quantity: "power", value: 9_000, verified_time: true },
          { ...sample, value: 48_315_586, observed_at: "2026-01-01T10:02:10Z" },
        ]}
      />,
    );
    const power = screen.getByRole("figure", { name: "Power" });
    const energy = screen.getByRole("figure", { name: "Energy counter" });
    expect(within(power).queryByText(/does not report when/)).toBeNull();
    expect(within(energy).getByText(/does not report when it took each reading/)).toBeVisible();
    expect(within(energy).getByText(/^Received /)).toBeVisible();
  });

  it("keeps the counter's last digit when it reaches zero", () => {
    renderApp(
      <MeterHistory
        hours={24}
        end={Date.parse("2026-01-01T10:03:00Z")}
        truncated={false}
        points={[
          { ...sample, quantity: "power", value: 9_000 },
          { ...sample, value: 48_320_000 },
        ]}
      />,
    );
    expect(screen.getAllByText("9.0 W").filter((node) => !node.closest("[hidden]"))).toHaveLength(
      1,
    );
    expect(
      screen.getAllByText("48.320 kWh").filter((node) => !node.closest("[hidden]")),
    ).toHaveLength(1);
  });

  it("breaks the line across a pause in readings instead of bridging it", () => {
    const minute = 60_000;
    const samples = [0, 1, 2, 3, 30, 31].map((at) => ({ time: at * minute, value: at }));
    const result = withGaps(samples);
    expect(result).toHaveLength(7);
    expect(result[4]).toEqual({ time: 3 * minute + 1, value: null });
    expect(withGaps(samples.slice(0, 4))).toEqual(samples.slice(0, 4));
  });

  it("puts a flat series on a round, readable scale that never goes below zero", () => {
    expect(valueScale("energy", 22.96, 22.96).ticks).toEqual([22.95, 22.975, 23, 23.025, 23.05]);
    expect(valueScale("power", 4.9, 5.1).ticks).toEqual([0, 2.5, 5, 7.5, 10]);
    expect(valueScale("power", 8, 230).ticks).toEqual([0, 100, 200, 300, 400]);
    expect(valueScale("energy", 48, 50.2).domain).toEqual([48, 52]);
  });
});
