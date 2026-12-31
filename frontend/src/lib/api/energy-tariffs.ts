import { getJson, sendJson } from "./request";

export interface TariffBand {
  start_minute: number;
  end_minute: number;
  rate_per_kwh: string;
}

export interface TariffException {
  day: string;
  bands: TariffBand[];
}

export interface TariffCalendar {
  currency: string;
  zone: string;
  /** Monday through Sunday, with minute boundaries in the calendar's zone. */
  weekdays: TariffBand[][];
  exceptions: TariffException[];
}

type TariffConfiguration = ({ kind: "calendar" } & TariffCalendar) | { kind: "disabled" };

export type TariffRevision = TariffConfiguration & {
  version: number;
  effective_at: string;
  recorded_at: string;
};

export type TariffWrite = TariffConfiguration & {
  previous_version: number | null;
  effective_at: string | null;
};

export interface TariffSchedule {
  latest_version: number | null;
  current: TariffRevision | null;
  future: TariffRevision[];
  has_more: boolean;
}

const tariffPath = (printerId: number) => `/api/v1/printers/${printerId}/energy-tariffs`;

export function readTariffSchedule(printerId: number, afterVersion: number, signal: AbortSignal) {
  const path = tariffPath(printerId);
  return getJson<TariffSchedule>(afterVersion ? `${path}?after_version=${afterVersion}` : path, {
    signal,
  });
}

export function publishTariffRevision(printerId: number, payload: TariffWrite) {
  return sendJson<TariffRevision>(tariffPath(printerId), "POST", payload);
}
