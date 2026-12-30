/**
 * One money format for every screen. Amounts come as exact decimal strings and
 * currencies as codes a person typed, so an amount must keep its digits, an
 * unknown one must not read as free, and no code may throw.
 */
import { afterEach, describe, expect, it } from "vitest";

import { exactMoneyTitle, formatAmount, formatMoney } from "@/lib/currency";
import { setLocale } from "@/lib/locale";

afterEach(() => setLocale("en"));

describe("formatMoney", () => {
  it.each([
    ["607.16", "USD", "$607.16"],
    ["1234.56", "EUR", "€1,234.56"],
    ["1234.56", "JPY", "¥1,235"],
    ["12.1234", "KWD", "KWD\u00a012.123"],
    ["5", "CAD", "CA$5.00"],
    ["-0.1", "EUR", "-€0.10"],
  ])("shows %s %s as %s", (value, currency, shown) => {
    expect(formatMoney(value, currency)).toBe(shown);
  });

  it("puts the sign where the reader's language puts it", () => {
    setLocale("es");
    expect(formatMoney("607.16", "EUR")).toBe("607,16\u00a0€");
  });

  it("keeps an amount too small for the currency from reading as zero", () => {
    expect(formatMoney("0.00123", "USD")).toBe("$0.0012");
  });

  it("keeps the extra digits of a rate", () => {
    expect(formatMoney("1.123456", "USD", { rate: true })).toBe("$1.123456");
  });

  it("keeps every digit of an amount beyond a double", () => {
    expect(formatMoney("90071992547409931.25", "USD")).toBe("$90,071,992,547,409,931.25");
  });

  it.each([null, undefined, ""])("shows a dash for the missing amount %s", (value) => {
    expect(formatMoney(value, "USD")).toBe("—");
  });

  it("shows a code that names no currency after the amount", () => {
    expect(formatMoney("5", "NOTACODE")).toBe("5.00 NOTACODE");
  });

  it("shows the amount alone without a currency", () => {
    expect(formatMoney("5", null)).toBe("5.00");
  });
});

describe("formatAmount", () => {
  it("leaves the currency to the column heading", () => {
    expect(formatAmount("1234.5", "USD")).toBe("1,234.50");
    expect(formatAmount("1234.5", "JPY")).toBe("1,235");
  });

  it("shows a dash for a missing amount", () => {
    expect(formatAmount(null, "USD")).toBe("—");
  });
});

describe("exactMoneyTitle", () => {
  it("gives the stored digits the amount hides", () => {
    expect(exactMoneyTitle("8.11375", "USD")).toBe("$8.11375");
    expect(exactMoneyTitle("8.11", "USD")).toBeUndefined();
  });
});
