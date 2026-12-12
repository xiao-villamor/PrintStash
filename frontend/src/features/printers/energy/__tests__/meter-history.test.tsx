/** The reading table retains source values, explicit zero and separate counter intervals. */
import { fireEvent, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { MeterPoint } from "@/lib/api/energy";
import { renderApp } from "@/test-support/render";
import { MeterHistory } from "../meter-history";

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
    expect(within(table).getByText("0 kWh")).toBeInTheDocument();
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
});
