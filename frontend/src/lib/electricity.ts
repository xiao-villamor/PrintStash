import { formatNumber } from "@/lib/format";

/**
 * The one way PrintStash shows electricity, on the printer, in cost reports
 * and in Statistics. Smart plugs resolve power to a tenth of a watt and energy
 * to a watt-hour, so every power reads in watts with one decimal and every
 * energy amount in kilowatt-hours with three: a counter, a print's consumption
 * and a report total alike. Fixed digits keep a value from shortening as its
 * last digit reaches zero. Repository guards keep units and conversions here.
 */
export const POWER_UNIT = "W";
export const ENERGY_UNIT = "kWh";
const POWER_DIGITS = 1;
const ENERGY_DIGITS = 3;
const SMALLEST_ENERGY = 10 ** -ENERGY_DIGITS;

function fixed(value: number, digits: number) {
  return formatNumber(value, { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

/** A power in watts, as a number without its unit. */
export function powerNumber(watts: number) {
  return fixed(watts, POWER_DIGITS);
}

/** An energy in kilowatt-hours, as a number without its unit. */
export function energyNumber(kwh: number) {
  return fixed(kwh, ENERGY_DIGITS);
}

export function formatPower(watts: number) {
  return `${powerNumber(watts)} ${POWER_UNIT}`;
}

/** An amount in kilowatt-hours; report decimals arrive as text. */
export function formatEnergy(kwh: number | string) {
  const amount = Number(kwh);
  // Below a watt-hour is still energy used, never a written zero.
  if (amount > 0 && amount < SMALLEST_ENERGY / 2)
    return `< ${energyNumber(SMALLEST_ENERGY)} ${ENERGY_UNIT}`;
  return `${energyNumber(amount)} ${ENERGY_UNIT}`;
}

/**
 * The energy of many prints together, for a report's figures. From one kilowatt-hour it reads
 * to a tenth; a smaller total keeps its watt-hours.
 */
export function formatEnergyTotal(kwh: number | string) {
  const amount = Number(kwh);
  return amount < 1 ? formatEnergy(amount) : `${fixed(amount, 1)} ${ENERGY_UNIT}`;
}

/** A nominal power in watts as kilowatts, to price it per kilowatt-hour. */
export function kilowattsFromWatts(watts: number) {
  return watts / 1000;
}

/** Plugs report milliwatts; the API stores power readings in them. */
export function wattsFromMilliwatts(milliwatts: number) {
  return milliwatts / 1000;
}

/** Plugs report milliwatt-hours; the API stores energy readings in them. */
export function kwhFromMilliwattHours(milliwattHours: number) {
  return milliwattHours / 1_000_000;
}
