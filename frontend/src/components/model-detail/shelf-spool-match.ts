export function filamentHex(value: string | null): string | null {
  return value && /^#?[0-9a-f]{6}$/iu.test(value) ? value.replace(/^#/u, "").toUpperCase() : null;
}

function toOklab(hex: string) {
  const linear = (start: number) => {
    const channel = Number.parseInt(hex.slice(start, start + 2), 16) / 255;
    return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
  };
  const r = linear(0);
  const g = linear(2);
  const b = linear(4);
  const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b);
  const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b);
  const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b);
  return [
    0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s,
    1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s,
    0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s,
  ] as const;
}

export function colorDistance(expected: string | null, actual: string | null): number | null {
  const first = filamentHex(expected);
  const second = filamentHex(actual);
  if (!first || !second) return null;
  if (first === second) return 0;
  const [l1, a1, b1] = toOklab(first);
  const [l2, a2, b2] = toOklab(second);
  return Math.hypot(l1 - l2, a1 - a2, b1 - b2);
}

export function isCloseColor(distance: number | null): distance is number {
  return distance !== null && distance <= 0.08;
}
