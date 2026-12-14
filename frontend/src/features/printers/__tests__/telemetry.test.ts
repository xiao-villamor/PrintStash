/** Heater history records only observed temperatures and breaks at reporting gaps. */
import { describe, expect, it } from "vitest";

import {
  activePrintState,
  emptyHeaterHistory,
  heaterSegments,
  HEATER_GAP_MS,
  HEATER_SAMPLE_LIMIT,
  HEATER_WINDOW_MS,
  niceTimeTicks,
  observeHeaters,
  temperatureTicks,
} from "../telemetry";

describe("printer telemetry", () => {
  it.each(["printing", "paused", "running"])("recognizes active state %s", (state) => {
    expect(activePrintState(state)).toBe(state === "running" ? "printing" : state);
  });

  it.each(["standby", "complete", "cancelled", "error", undefined])(
    "rejects non-active state %s",
    (state) => {
      expect(activePrintState(state)).toBeNull();
    },
  );

  it("plots only the heater that reported a measurement in each frame", () => {
    const initial = observeHeaters(emptyHeaterHistory, { extruder: { temperature: 0 } }, 10, 0);
    const next = observeHeaters(initial, { heater_bed: { temperature: 25 } }, 20, 0);
    expect(next).toEqual({
      extruder: [{ at: 10, degrees: 0, connection: 0 }],
      heater_bed: [{ at: 20, degrees: 25, connection: 0 }],
    });
  });

  it("ignores frames without valid observed temperatures", () => {
    const initial = observeHeaters(emptyHeaterHistory, { extruder: { temperature: 22 } }, 10, 0);
    expect(
      observeHeaters(
        initial,
        { extruder: { target: 60 }, heater_bed: { temperature: NaN } },
        20,
        0,
      ),
    ).toBe(initial);
  });

  it.each([null, NaN, undefined])("breaks a line at an unavailable measurement (%s)", (value) => {
    const initial = observeHeaters(emptyHeaterHistory, { extruder: { temperature: 22 } }, 10, 0);
    const unknown = observeHeaters(initial, { extruder: { temperature: value } }, 20, 0, true);
    const resumed = observeHeaters(unknown, { extruder: { temperature: 22 } }, 20, 0);
    expect(
      heaterSegments(resumed.extruder).map((segment) => segment.map((sample) => sample.at)),
    ).toEqual([[10], [20]]);
  });

  it("caps dense reports per heater", () => {
    let history = emptyHeaterHistory;
    for (let at = 0; at <= HEATER_SAMPLE_LIMIT; at++) {
      history = observeHeaters(history, { extruder: { temperature: 20 } }, at, 0);
    }
    expect(history.extruder).toHaveLength(HEATER_SAMPLE_LIMIT);
    expect(history.extruder[0].at).toBe(1);
  });

  it("drops observations older than the chart window", () => {
    const initial = observeHeaters(emptyHeaterHistory, { extruder: { temperature: 22 } }, 0, 0);
    const next = observeHeaters(
      initial,
      { extruder: { temperature: 24 } },
      HEATER_WINDOW_MS + 1,
      0,
    );
    expect(next.extruder).toHaveLength(1);
  });

  it("uses one sample per timestamp", () => {
    const initial = observeHeaters(emptyHeaterHistory, { extruder: { temperature: 22 } }, 10, 0);
    const next = observeHeaters(initial, { extruder: { temperature: 24 } }, 10, 0);
    expect(next.extruder).toEqual([{ at: 10, degrees: 24, connection: 0 }]);
  });

  it("breaks lines at reconnects or after a gap in observations", () => {
    const last = HEATER_GAP_MS + 30;
    const sample = (at: number, connection: number) => ({ at, connection, degrees: 21 });
    expect(heaterSegments([sample(0, 0), sample(10, 0), sample(20, 1), sample(last, 1)])).toEqual([
      [sample(0, 0), sample(10, 0)],
      [sample(20, 1)],
      [sample(last, 1)],
    ]);
  });
});

describe("temperature ticks", () => {
  it.each([
    { readings: [25, 24.6, null], ticks: [0, 20, 40, 60] },
    { readings: [215, 60, 220], ticks: [0, 100, 200, 300] },
    { readings: [61, 40], ticks: [0, 20, 40, 60, 80] },
  ])("rounds a peak of $readings to $ticks", ({ readings, ticks }) => {
    expect(temperatureTicks(readings)).toEqual(ticks);
  });

  it("shows a room-temperature scale when nothing was read", () => {
    expect(temperatureTicks([null, undefined])).toEqual([0, 20, 40, 60]);
  });
});

describe("time ticks", () => {
  const iso = (ticks: number[]) => ticks.map((at) => new Date(at).toISOString().slice(11, 16));

  it("marks a quarter hour every few minutes on the clock", () => {
    const from = Date.parse("2026-03-01T10:03:20Z");
    expect(iso(niceTimeTicks(from, from + 15 * 60_000, "UTC"))).toEqual([
      "10:05",
      "10:10",
      "10:15",
    ]);
  });

  it("puts a day's marks on the zone's round hours", () => {
    const from = Date.parse("2026-03-01T06:03:00Z");
    // Madrid is an hour ahead, so 06:00 local is 05:00 UTC.
    expect(iso(niceTimeTicks(from, from + 24 * 3_600_000, "Europe/Madrid"))).toEqual([
      "11:00",
      "17:00",
      "23:00",
      "05:00",
    ]);
  });
});
