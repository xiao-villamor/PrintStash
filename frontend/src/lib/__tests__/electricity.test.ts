/** Electricity reads at plug resolution, with the same digits everywhere. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import {
  formatEnergy,
  formatEnergyTotal,
  formatPower,
  kilowattsFromWatts,
  kwhFromMilliwattHours,
  wattsFromMilliwatts,
} from "@/lib/electricity";

describe("electricity", () => {
  it("reads power in tenths of a watt", () => {
    expect(formatPower(9)).toBe("9.0 W");
    expect(formatPower(wattsFromMilliwatts(165_432))).toBe("165.4 W");
  });

  it("reads energy in whole watt-hours, trailing zero included", () => {
    expect(formatEnergy(48.32)).toBe("48.320 kWh");
    expect(formatEnergy(kwhFromMilliwattHours(48_315_586))).toBe("48.316 kWh");
    // Report decimals arrive as text with their own precision.
    expect(formatEnergy("8.1234")).toBe("8.123 kWh");
    expect(formatEnergy("14.30")).toBe("14.300 kWh");
  });

  it("keeps zero distinct from energy too small to show", () => {
    expect(formatEnergy(0)).toBe("0.000 kWh");
    expect(formatEnergy(0.0002)).toBe("< 0.001 kWh");
    expect(formatEnergy(0.0005)).toBe("0.001 kWh");
  });

  it("rounds a total to a tenth of a kilowatt-hour", () => {
    expect(formatEnergyTotal("217.726")).toBe("217.7 kWh");
    expect(formatEnergyTotal(1.009)).toBe("1.0 kWh");
  });

  it("keeps the watt-hours of a total below one kilowatt-hour", () => {
    expect(formatEnergyTotal(0.232)).toBe("0.232 kWh");
    expect(formatEnergyTotal(0.0002)).toBe("< 0.001 kWh");
  });

  it("prices a nominal wattage per kilowatt-hour", () => {
    expect(kilowattsFromWatts(80)).toBe(0.08);
  });
});
