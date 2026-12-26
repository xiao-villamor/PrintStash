/** Display formats follow the selected application locale, not browser defaults. */
// @vitest-environment node
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  formatBytes,
  formatCalendarDate,
  formatCardDuration,
  formatGrams,
  formatNumber,
  isEarlierApiInstant,
  parseApiInstant,
  parseDecimalInput,
  timeAgo,
  timeAgoShort,
} from "@/lib/format";
import { formatCurrency } from "@/lib/currency";
import { setLocale } from "@/lib/locale";
afterEach(() => {
  vi.useRealTimers();
  setLocale("en");
});
describe("localized display", () => {
  it.each([
    ["en", "1h 24m", "30m 12s", "6.8"],
    ["es", "1h 24min", "30min 12s", "6,8"],
    ["de", "1h 24min", "30min 12s", "6,8"],
    ["fr", "1h 24min", "30min 12s", "6,8"],
    ["ja", "1時間 24分", "30分 12秒", "6.8"],
    ["zh-CN", "1小时 24分钟", "30分钟 12秒", "6.8"],
  ] as const)(
    "keeps compact card units and regional formats in %s",
    (locale, long, short, decimal) => {
      setLocale(locale);
      expect(formatCardDuration(5040)).toBe(long);
      expect(formatCardDuration(1812)).toBe(short);
      expect(formatGrams(6.8)).toBe(`${decimal}g`);
      expect(formatNumber(6.8)).toBe(decimal);
      expect(formatCurrency(1234.5, "EUR")).toBe(
        new Intl.NumberFormat(locale, { style: "currency", currency: "EUR" }).format(1234.5),
      );
      const instant = "2026-05-01T12:00:00Z";
      expect(formatCalendarDate(instant)).toBe(
        new Intl.DateTimeFormat(locale, { month: "short", day: "numeric" }).format(
          new Date(instant),
        ),
      );
    },
  );
  it.each([
    "2026-01-01T03:23:06.123456",
    "2026-01-01 03:23:06.123456",
    "2026-01-01T03:23:06.123456Z",
    "2025-12-31T19:23:06.123456-08:00",
    "2026-01-01T08:53:06.123456+05:30",
  ])("parses the API instant %s as the same UTC time", (value) => {
    expect(parseApiInstant(value)?.toISOString()).toBe("2026-01-01T03:23:06.123Z");
  });

  it.each([
    ["2026-01-01T10:00:00Z", "2026-01-01T10:00:00.000001", true],
    ["2026-01-01 10:00:00.012345", "2026-01-01T12:00:00.012344+02:00", false],
    ["2026-01-01T12:00:00.123+02:00", "2026-01-01T10:00:00.123000Z", false],
    ["2026-01-01T00:00:00+02:00", "2025-12-31T23:00:00Z", true],
    ["unknown", "2026-01-01T00:00:00Z", false],
  ] as const)("orders API instants %s and %s", (left, right, earlier) => {
    expect(isEarlierApiInstant(left, right)).toBe(earlier);
  });

  it.each([null, undefined, "", "2026-01-01", "2026-01-01T99:23:06", "unknown"])(
    "leaves non-instant input %s unparsed",
    (value) => expect(parseApiInstant(value)).toBeNull(),
  );

  it("formats values using the selected locale independently of the browser", () => {
    setLocale("es");
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-06-14T12:00:00Z"));
    expect(formatNumber(1.5)).toBe("1,5");
    expect(formatBytes(1536)).toBe("1,5 KB");
    expect(formatCurrency(12.5, "EUR")).toBe("12,50 €");
    expect(timeAgoShort("2026-06-13T06:00:00Z")).toBe("ayer");
    expect(timeAgo("2026-05-01T12:00:00Z")).toBe("1 may");
    setLocale("en");
    expect(formatNumber(1.5)).toBe("1.5");
  });

  it("uses localized names for display options", async () => {
    const { CARD_METRIC_OPTIONS } = await import("@/lib/card-metrics");
    const { METADATA_FIELDS } = await import("@/lib/metadata-preferences");
    setLocale("es");
    expect(CARD_METRIC_OPTIONS.find((option) => option.id === "file_count")?.label).toBe(
      "Nº de archivos",
    );
    expect(METADATA_FIELDS.find((option) => option.id === "printer_profile")?.label).toBe(
      "Perfil de impresora",
    );
  });
});

describe("parseDecimalInput", () => {
  it.each([
    { input: " 0 ", expected: 0 },
    { input: " ,65 ", expected: 0.65 },
    { input: ".65", expected: 0.65 },
    { input: "19.", expected: 19 },
    { input: "1e-7", expected: 0.0000001 },
  ])("reads the decimal input $input", ({ input, expected }) => {
    expect(parseDecimalInput(input)).toBe(expected);
  });

  it.each([
    { label: "empty", input: "" },
    { label: "separator only", input: "," },
    { label: "internal spaces", input: "1 234,56" },
    { label: "out of range", input: "9".repeat(309) },
  ])("rejects $label decimal input", ({ input }) => {
    expect(parseDecimalInput(input)).toBeNull();
  });
});
