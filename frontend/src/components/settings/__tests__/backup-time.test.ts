/*
 * The daily backup is stored as a UTC time and set on the browser's clock.
 *
 * Offsets follow `Date.getTimezoneOffset`: minutes to add to local time to reach UTC,
 * so they are negative east of Greenwich. A time that crosses midnight must stay a
 * time of day.
 */
// @vitest-environment node
import { afterEach, describe, expect, it } from "vitest";

import {
  formatUtcTime,
  localTimeZoneName,
  localToUtcTime,
  utcToLocalTime,
} from "@/components/settings/backup-time";
import { setLocale } from "@/lib/locale";

const ZONES = [
  { zone: "Greenwich", offset: 0, utc: "02:00", local: "02:00" },
  { zone: "Madrid in summer", offset: -120, utc: "02:00", local: "04:00" },
  { zone: "Madrid across midnight", offset: -120, utc: "23:30", local: "01:30" },
  { zone: "New York across midnight", offset: 300, utc: "02:00", local: "21:00" },
  { zone: "Kathmandu", offset: -345, utc: "02:00", local: "07:45" },
];

describe("utcToLocalTime", () => {
  it.each(ZONES)("shows the stored time in $zone", ({ offset, utc, local }) => {
    expect(utcToLocalTime(utc, offset)).toBe(local);
  });

  it("shows nothing for a time that is not set", () => {
    expect(utcToLocalTime("", -120)).toBe("");
  });
});

describe("localToUtcTime", () => {
  it.each(ZONES)("stores a time chosen in $zone", ({ offset, utc, local }) => {
    expect(localToUtcTime(local, offset)).toBe(utc);
  });

  it("stores nothing for a cleared field", () => {
    expect(localToUtcTime("", -120)).toBe("");
  });
});

describe("formatUtcTime", () => {
  afterEach(() => setLocale("en"));

  it("writes the time as the language does", () => {
    const now = new Date("2026-01-15T00:00:00Z");
    const local = new Date("2026-01-15T17:05:00Z");
    setLocale("de");
    const pad = (value: number) => String(value).padStart(2, "0");
    expect(formatUtcTime("17:05", now)).toBe(`${pad(local.getHours())}:${pad(local.getMinutes())}`);
  });
});

describe("localTimeZoneName", () => {
  it.each([
    { zone: "Europe/Madrid", name: "Madrid" },
    { zone: "America/Argentina/Buenos_Aires", name: "Buenos Aires" },
    { zone: "UTC", name: "UTC" },
  ])("names $zone by its place", ({ zone, name }) => {
    expect(localTimeZoneName(zone)).toBe(name);
  });
});
