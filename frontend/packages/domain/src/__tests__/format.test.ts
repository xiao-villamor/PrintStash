/*
 * The em dash is the contract. Every formatter here answers the same question —
 * "what do I show when there is no value?" — and the answer must never be a
 * number.
 *
 * `formatGrams(null)` rendering "0 g" tells a user their print used no filament,
 * which is a fact they might act on; the em dash tells them PrintStash does not
 * know. Recorded zero values remain numbers: a free print, no measured filament,
 * or zero elapsed seconds must stay distinct from an absent measurement.
 *
 * The unit-scaling and duration cases exist because a wrong boundary is silently
 * plausible: 1023 bytes shown as "1.0 KB" or 59 minutes as "0h 59m" both read as
 * correct until somebody compares two models side by side.
 */

import { afterEach, describe, expect, it, vi } from "vitest";

import {
  formatBytes,
  formatCalendarDate,
  pluralRules,
  formatCost,
  formatDuration,
  formatGrams,
  formatMillimeters,
  formatPercent,
  formatTemperature,
  timeAgo,
  timeAgoShort,
} from "../format";

describe("formatBytes", () => {
  describe.each(["en", "de"] as const)("in %s", (locale) => {
    it.each([
      { label: "null", bytes: null, en: "—", de: "—" },
      { label: "undefined", bytes: undefined, en: "—", de: "—" },
      { label: "zero", bytes: 0, en: "0 B", de: "0 B" },
      { label: "the last byte before KB", bytes: 1023, en: "1,023 B", de: "1.023 B" },
      { label: "one KB", bytes: 1024, en: "1 KB", de: "1 KB" },
      { label: "1.5 KB", bytes: 1536, en: "1.5 KB", de: "1,5 KB" },
      { label: "10.5 KB", bytes: 10752, en: "10.5 KB", de: "10,5 KB" },
      { label: "the last byte before MB", bytes: 1024 ** 2 - 1, en: "1,024 KB", de: "1.024 KB" },
      { label: "one MB", bytes: 1024 ** 2, en: "1 MB", de: "1 MB" },
    ])("formats $label", (entry) => {
      expect(formatBytes(entry.bytes, locale)).toBe(entry[locale]);
    });
  });

  it("scales into the right unit and rounds to one decimal", () => {
    expect(formatBytes(512)).toBe("512 B");
    expect(formatBytes(1024)).toBe("1 KB");
    expect(formatBytes(1536)).toBe("1.5 KB");
    expect(formatBytes(1024 * 1024)).toBe("1 MB");
    expect(formatBytes(5.5 * 1024 * 1024 * 1024)).toBe("5.5 GB");
  });

  it("caps at the largest known unit (TB)", () => {
    expect(formatBytes(1024 ** 5)).toContain("TB");
  });
});

describe("formatDuration", () => {
  it("renders an em dash for missing or negative duration", () => {
    expect(formatDuration(-5)).toBe("—");
    expect(formatDuration(null)).toBe("—");
    expect(formatDuration(undefined)).toBe("—");
    expect(formatDuration(NaN)).toBe("—");
  });

  it("preserves a recorded zero duration", () => {
    expect(formatDuration(0)).toBe("0s");
  });

  it("uses h+m above an hour", () => {
    expect(formatDuration(3661)).toBe("1h 1m");
  });

  it("uses m+s below an hour", () => {
    expect(formatDuration(125)).toBe("2m 5s");
  });

  it("uses seconds only below a minute", () => {
    expect(formatDuration(42)).toBe("42s");
  });
});

describe("formatPercent, formatTemperature, formatGrams, formatMillimeters, formatCost", () => {
  it("render an em dash for null/undefined", () => {
    expect(formatMillimeters(null)).toBe("—");
    expect(formatPercent(undefined)).toBe("—");
    expect(formatPercent(null)).toBe("—");
    expect(formatGrams(null)).toBe("—");
    expect(formatTemperature(undefined)).toBe("—");
    expect(formatCost(null)).toBe("—");
    expect(formatCost(undefined)).toBe("—");
    expect(formatMillimeters(NaN)).toBe("—");
    expect(formatGrams(NaN)).toBe("—");
    expect(formatCost(NaN)).toBe("—");
  });

  it("apply their unit suffix to real values", () => {
    expect(formatMillimeters(0.2)).toBe("0.2mm");
    expect(formatPercent(20)).toBe("20%");
    expect(formatPercent(88.88888888888889)).toBe("88.9%");
    expect(formatGrams(15)).toBe("15g");
    expect(formatGrams(1231.0000000000002)).toBe("1,231g");
    expect(formatTemperature(210)).toBe("210°C");
    expect(formatCost(24.5)).toBe("24.50");
  });

  it("preserve a meaningful zero for percent and temperature", () => {
    // 0% infill (vase mode) and a 0 °C unheated bed are real measurements, not
    // missing data — they must not collapse to an em dash.
    expect(formatPercent(0)).toBe("0%");
    expect(formatTemperature(0)).toBe("0°C");
  });

  it("preserves recorded zero weight", () => {
    expect(formatGrams(0)).toBe("0g");
  });

  it("preserves recorded zero length", () => {
    expect(formatMillimeters(0)).toBe("0mm");
  });

  it("preserves recorded zero cost", () => {
    expect(formatCost(0)).toBe("0.00");
    expect(formatCost(0, "es")).toBe("0,00");
  });
});

describe("timeAgo", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  function freezeAt(iso: string) {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(iso));
  }

  it("uses the locale's word for the current moment", () => {
    freezeAt("2026-06-14T12:00:30Z");
    expect(timeAgo("2026-06-14T12:00:00Z")).toBe("now");
  });

  it("renders minutes, hours, and days", () => {
    freezeAt("2026-06-14T12:00:00Z");
    expect(timeAgo("2026-06-14T11:45:00Z")).toBe("15m ago");
    expect(timeAgo("2026-06-14T09:00:00Z")).toBe("3h ago");
    expect(timeAgo("2026-06-11T12:00:00Z")).toBe("3d ago");
  });

  it("falls back to an absolute date beyond a week", () => {
    freezeAt("2026-06-14T12:00:00Z");
    expect(timeAgo("2026-05-01T12:00:00Z")).toMatch(/May/);
  });

  it("timeAgoShort uses words for today/yesterday", () => {
    freezeAt("2026-06-14T12:00:00Z");
    expect(timeAgoShort("2026-06-14T06:00:00Z")).toBe("today");
    expect(timeAgoShort("2026-06-13T06:00:00Z")).toBe("yesterday");
    expect(timeAgoShort("2026-06-11T12:00:00Z")).toBe("3 days ago");
  });

  it("timeAgoShort falls back to a date past the week it counts in days", () => {
    // Beyond a week "N days ago" stops being something a reader can place, so
    // the absolute date takes over.
    freezeAt("2026-06-14T12:00:00Z");

    expect(timeAgoShort("2026-05-01T12:00:00Z")).toBe("May 1");
  });
});

describe("date labels across renders", () => {
  afterEach(() => vi.useRealTimers());

  it("follows locale changes for relative labels", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-06-14T12:00:00Z"));
    const date = "2026-06-13T12:00:00Z";
    expect(timeAgoShort(date, "en")).toBe("yesterday");
    expect(timeAgoShort(date, "es")).toBe("ayer");
    expect(timeAgoShort(date, "en")).toBe("yesterday");
    expect(timeAgo(date, "es")).toBe("ayer");
  });

  it("updates labels as time advances", () => {
    vi.useFakeTimers();
    const date = "2026-06-14T06:00:00Z";
    vi.setSystemTime(new Date("2026-06-14T12:00:00Z"));
    expect(timeAgoShort(date)).toBe("today");
    vi.setSystemTime(new Date("2026-06-15T12:00:00Z"));
    expect(timeAgoShort(date)).toBe("yesterday");
  });

  it("follows locale changes for absolute labels", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-06-14T12:00:00Z"));
    const date = "2026-05-01T12:00:00Z";
    expect(timeAgoShort(date, "en")).toBe("May 1");
    expect(timeAgoShort(date, "es")).toBe("1 may");
    expect(timeAgo(date, "en")).toBe("May 1");
  });

  it("retains invalid date display", () => {
    expect(timeAgo("invalid", "en")).toBe("Invalid Date");
    expect(timeAgoShort("invalid", "es")).toBe("Invalid Date");
  });
});

describe("locale display helpers", () => {
  it("reuses plural rules within a locale without mixing locales", () => {
    const english = pluralRules("en");
    expect(english.select(1)).toBe("one");
    expect(english.select(2)).toBe("other");
    expect(pluralRules("en")).toBe(english);
    const arabic = pluralRules("ar");
    expect(arabic.select(2)).toBe("two");
    expect(arabic).not.toBe(english);
  });

  it("formats the short calendar date independently of elapsed time", () => {
    expect(formatCalendarDate("2026-05-01T12:00:00Z")).toBe("May 1");
    expect(formatCalendarDate("2026-05-01T12:00:00Z", "es")).toBe("1 may");
    expect(formatCalendarDate("invalid")).toBe("Invalid Date");
  });
});
