import { currentLocale, translate, uiText, type Locale, type MessageKey } from "@/lib/locale";
import { formatNumber } from "@/lib/format";
import type { MaterialSlotRead, SpoolRead } from "@/types";

const knownColors: ReadonlyMap<string, MessageKey> = new Map([
  ["#FF0000", "Red"],
  ["#0000FF", "Blue"],
  ["#008000", "Green"],
  ["#FFFFFF", "White"],
  ["#000000", "Black"],
  ["#FFFF00", "Yellow"],
  ["#FFA500", "Orange"],
  ["#800080", "Purple"],
  ["#808080", "Gray"],
  ["#FFC0CB", "Pink"],
  ["#A52A2A", "Brown"],
  ["#00FFFF", "Cyan"],
  ["#FF00FF", "Magenta"],
]);

/** The colour picker's starting value when a material has no colour yet. */
export const DEFAULT_FILAMENT_HEX = "#808080";

function colorName(hex: string): MessageKey {
  const exact = knownColors.get(hex);
  if (exact) return exact;
  const [r, g, b] = [1, 3, 5].map((at) => Number.parseInt(hex.slice(at, at + 2), 16) / 255);
  const max = Math.max(r, g, b);
  const min = Math.min(r, g, b);
  const chroma = max - min;
  const light = (max + min) / 2;
  if (light < 0.12) return "Black";
  if (light > 0.95) return "White";
  if (chroma < 0.1) return light > 0.88 ? "White" : light < 0.16 ? "Black" : "Gray";
  const sector =
    max === r
      ? ((g - b) / chroma + 6) % 6
      : max === g
        ? (b - r) / chroma + 2
        : (r - g) / chroma + 4;
  const hue = sector * 60;
  if (hue >= 15 && hue < 70 && light > 0.7 && chroma < 0.35) return "Beige";
  if (hue < 15 || hue >= 345) return light > 0.7 ? "Pink" : "Red";
  if (hue < 45) return light < 0.4 || chroma < 0.35 ? "Brown" : "Orange";
  if (hue < 65) return light < 0.25 ? "Brown" : "Yellow";
  if (hue < 165) return "Green";
  if (hue < 200) return "Cyan";
  if (hue < 248) return "Blue";
  if (hue < 290) return "Purple";
  if (hue < 325 && light < 0.7) return light < 0.42 ? "Purple" : "Magenta";
  return "Pink";
}

export function spoolDisplayColor(
  raw: string | null,
  locale: Locale = currentLocale(),
): { hex: string; label: string } | null {
  if (!raw) return null;
  const value = raw.trim();
  if (!/^#?[\da-f]{6}$/i.test(value)) return null;
  const hex = `#${value.replace(/^#/, "").toUpperCase()}`;
  return { hex, label: translate(locale, colorName(hex)) };
}

export function spoolWeight(grams: number | null): string {
  if (grams === null) return uiText("Unknown");
  if (grams === 0) return uiText("materials.exhausted");
  const precision = 0.001;
  if (grams > 0 && grams < precision) {
    return uiText("materials.belowWeight", {
      weight: uiText("materials.grams", { weight: formatNumber(precision) }),
    });
  }
  const weight = formatNumber(
    grams,
    Math.abs(grams) < precision ? { maximumSignificantDigits: 3 } : { maximumFractionDigits: 3 },
  );
  const withUnit = uiText("materials.grams", { weight });
  return grams < 0 ? uiText("materials.negativeStock", { weight: withUnit }) : withUnit;
}

export function spoolIdentityLabel(id: number, name: string | null): string {
  const label = name?.trim();
  return label ? `#${id} · ${label}` : `#${id}`;
}

/**
 * The spool number a material station gives a slot. Its inventory is unverified.
 * Written lanes never prove a spool, so theirs stands beside an unknown state.
 */
export function stationSpoolReference(
  slot: Pick<MaterialSlotRead, "source" | "state" | "external_spool_id" | "stale">,
): string | null {
  const described = slot.state === "loaded" || slot.source === "moonraker_lanes";
  if (slot.stale || !described || slot.external_spool_id == null) return null;
  const number = slot.external_spool_id;
  switch (slot.source) {
    case "qidi_box":
      return uiText("materials.filamanSpoolReference", { number });
    case "snapmaker_u1":
    case "happy_hare":
    case "moonraker_lanes":
      return uiText("materials.spoolmanSpoolReference", { number });
    default:
      return null;
  }
}

export function spoolLocationLabel(spool: Pick<SpoolRead, "location">): string {
  const location = spool.location?.trim();
  return location
    ? uiText("materials.spoolmanLocation", { location })
    : uiText("materials.unknownSpoolmanLocation");
}

function fold(text: string, locale: Locale): string {
  return text.toLocaleLowerCase(locale).normalize("NFKD").replace(/\p{M}/gu, "");
}

type SpoolSearchRow = {
  text: string;
  numbers: readonly string[];
  colorHex: string | null;
};

type SearchableSpool = Pick<
  SpoolRead,
  "id" | "name" | "filament_name" | "material" | "vendor_name" | "location" | "color_hex"
>;

export function buildSpoolSearchIndex(
  rows: readonly SearchableSpool[],
  locale: Locale = currentLocale(),
): ReadonlyMap<number, SpoolSearchRow> {
  return new Map(
    rows.map((spool) => {
      const color = spoolDisplayColor(spool.color_hex, locale);
      const description = fold(
        [spool.name, spool.filament_name, spool.material, spool.vendor_name, spool.location]
          .filter(Boolean)
          .join(" "),
        locale,
      );
      return [
        spool.id,
        {
          text: color
            ? `${description} ${fold(`${color.hex} ${color.label}`, locale)}`
            : description,
          numbers: description.match(/\d+/g) ?? [],
          colorHex: color?.hex.toLowerCase() ?? null,
        },
      ];
    }),
  );
}

export function spoolMatcher(
  index: ReadonlyMap<number, SpoolSearchRow>,
  input: string,
  locale: Locale = currentLocale(),
): (id: number) => boolean {
  const terms = fold(input, locale)
    .trim()
    .split(/[\s·]+/u)
    .filter(Boolean);
  return (id) => {
    const row = index.get(id);
    if (!row) return false;
    return terms.every((term) => {
      const digits = term.startsWith("#") ? term.slice(1) : term;
      if (/^\d+$/.test(digits)) {
        const numericId = Number(digits);
        const isId = String(numericId) === digits && index.has(numericId);
        const isHex = row.colorHex === `#${digits}`;
        // A prefixed ID wins over an RGB code. Bare numbers can also be grades or shelf labels.
        if (term.startsWith("#")) return isId ? id === numericId : isHex;
        return (isId && id === numericId) || isHex || row.numbers.includes(digits);
      }
      return row.text.includes(term);
    });
  };
}

/** At or below this share of its net filament a spool reads as running low. */
export const LOW_SPOOL_PERCENT = 15;

/**
 * Spoolman keeps `remaining = initial − used`, so the two together give the
 * net filament the spool started with. Without both facts the share is unknown.
 */
export function spoolFillPercent(
  spool: Pick<SpoolRead, "remaining_weight" | "used_weight">,
): number | null {
  const remaining = spool.remaining_weight;
  const used = spool.used_weight;
  if (remaining === null || used === null) return null;
  if (remaining <= 0) return 0;
  const initial = remaining + Math.max(used, 0);
  return Math.min(100, (remaining / initial) * 100);
}

export function isLowSpool(percent: number): boolean {
  return percent <= LOW_SPOOL_PERCENT;
}
