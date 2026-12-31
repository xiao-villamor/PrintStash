/** Meter readings, errors and chart scales read the same on every energy screen. */
import { describe, expect, it } from "vitest";
import {
  diagnostic,
  energyDate,
  energyError,
  providerLabel,
  readingText,
  valueScale,
  withGaps,
} from "../presentation";
import { ApiError } from "@/lib/errors";

describe("energy presentation", () => {
  it.each([
    ["tasmota", "energy.tasmota"],
    ["home_assistant", "energy.homeAssistant"],
    ["shelly", "energy.shelly"],
  ] as const)("names the %s provider", (provider, key) => {
    expect(providerLabel(provider)).toBe(key);
  });

  it("formats only a known instant", () => {
    expect(energyDate(null, "en")).toBeNull();
    expect(energyDate("2026-03-01T10:00:00Z", "en")).toMatch(/2026|26/);
  });

  it("reads stored milli-units in the unit a person reads", () => {
    expect(readingText("power", 12_500)).toMatch(/12\.5\s*W/);
    expect(readingText("energy", 1_500_000)).toMatch(/1\.5\d*\s*kWh/);
  });

  it.each([
    [401, "energy_any", "energy.denied"],
    [403, "energy_any", "energy.denied"],
    [409, "energy_print_in_progress", "energy.printInProgress"],
    [409, "energy_probe_expired", "energy.expired"],
    [422, "energy_probe_required", "energy.expired"],
    [409, "energy_outlet_in_use", "energy.outletInUse"],
    [429, "rate_limited", "energy.slowDown"],
    [409, "energy_connection_changed", "energy.conflict"],
    [412, "edit_conflict", "energy.conflict"],
    [400, "bad", "energy.invalid"],
    [422, "bad", "energy.invalid"],
    [404, "gone", "energy.missing"],
    [410, "gone", "energy.missing"],
    [500, "boom", "energy.requestFailed"],
  ] as const)("names a %s %s response", (status, code, key) => {
    expect(energyError(new ApiError(status, code, code))).toBe(key);
  });

  it.each([
    [null, null],
    ["authentication", "energy.checkCredentials"],
    ["invalid_credential", "energy.checkCredentials"],
    ["timeout", "energy.checkReachability"],
    ["transport_failure", "energy.checkReachability"],
    ["dns_failure", "energy.checkReachability"],
    ["unsafe_target", "energy.checkDestination"],
    ["redirect", "energy.checkDestination"],
    ["tls_configuration", "energy.checkDestination"],
    ["not_found", "energy.checkSensor"],
    ["invalid_selection", "energy.checkSensor"],
    ["energy_no_sensors", "energy.checkSensor"],
    ["incompatible_sensor", "energy.checkSensor"],
    ["invalid_value", "energy.checkSensor"],
    ["unavailable", "energy.checkPublication"],
    ["energy_stale", "energy.checkPublication"],
    ["energy_freshness_unverified", "energy.checkPublication"],
    ["invalid_timestamp", "energy.checkPublication"],
    ["identity_changed", "energy.changedIdentity"],
    ["confirm_consumption_total", "energy.checkTotal"],
    ["something_new", "energy.checkFailed"],
  ] as const)("explains the %s diagnostic", (code, key) => {
    expect(diagnostic(code)).toBe(key);
  });

  it("keeps short series unchanged", () => {
    const samples = [
      { time: 0, value: 1 },
      { time: 10, value: 2 },
    ];
    expect(withGaps(samples)).toBe(samples);
  });

  it("breaks the line across an outage", () => {
    const samples = [0, 10, 20, 30, 200].map((time) => ({ time, value: 1 }));
    expect(withGaps(samples)).toEqual([
      { time: 0, value: 1 },
      { time: 10, value: 1 },
      { time: 20, value: 1 },
      { time: 30, value: 1 },
      { time: 31, value: null },
      { time: 200, value: 1 },
    ]);
  });

  it("starts power at zero with round ticks", () => {
    expect(valueScale("power", 40, 180)).toEqual({
      domain: [0, 200],
      ticks: [0, 50, 100, 150, 200],
    });
  });

  it("gives a flat counter a readable span", () => {
    const { domain, ticks } = valueScale("energy", 5, 5);
    expect(ticks).toEqual([5, 5.025, 5.05, 5.075, 5.1]);
    expect(domain).toEqual([5, 5.1]);
  });

  it("moves the window up when round ticks would fall short of the peak", () => {
    const { domain, ticks } = valueScale("energy", 9.99, 10.31);
    expect(ticks).toEqual([10, 10.1, 10.2, 10.3, 10.4]);
    expect(domain[1]).toBeGreaterThanOrEqual(10.31);
  });
});
