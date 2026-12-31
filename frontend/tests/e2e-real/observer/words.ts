/** The values of a list, as a report writes them. */
export const say = (values: string[]): string =>
  values.length ? values.toSorted().join(", ") : "nothing";

/** A text that may be absent, as a report writes it. */
export const quote = (value: string | null): string =>
  value === null ? "none" : JSON.stringify(value);

/** The beginning of a SHA-256, which is enough to tell two files apart. */
export const short = (sha256: string): string => sha256.slice(0, 12);
