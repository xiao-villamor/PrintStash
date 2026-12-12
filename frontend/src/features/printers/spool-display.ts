import { currentLocale, translate, uiText, type Locale, type MessageKey } from "@/lib/locale";
import { formatNumber } from "@/lib/format";
import type { SpoolRead } from "@/types";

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

/** Use names only for exact, known swatches. Other RGB colors keep their measured hex. */
export function spoolDisplayColor(
  raw: string | null,
  locale: Locale = currentLocale(),
): { hex: string; label: string } | null {
  if (!raw) return null;
  const value = raw.trim();
  if (!/^#?[\da-f]{6}$/i.test(value)) return null;
  const hex = `#${value.replace(/^#/, "").toUpperCase()}`;
  const name = knownColors.get(hex);
  return { hex, label: name ? translate(locale, name) : hex };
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
  locationNumbers: readonly string[];
  colorHex: string | null;
};

export function buildSpoolSearchIndex(
  rows: readonly SpoolRead[],
  locale: Locale = currentLocale(),
): ReadonlyMap<number, SpoolSearchRow> {
  return new Map(
    rows.map((spool) => {
      const color = spoolDisplayColor(spool.color_hex, locale);
      return [
        spool.id,
        {
          text: fold(
            [
              spool.name,
              spool.filament_name,
              spool.material,
              spool.vendor_name,
              color?.hex,
              color?.label,
              spool.location,
            ]
              .filter(Boolean)
              .join(" "),
            locale,
          ),
          locationNumbers: fold(spool.location ?? "", locale).match(/\d+/g) ?? [],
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
        // A prefixed catalog ID stays unambiguous. Bare digits can also name a shelf or RGB color.
        if (term.startsWith("#")) return isId ? id === numericId : isHex;
        return (isId && id === numericId) || isHex || row.locationNumbers.includes(digits);
      }
      return row.text.includes(term);
    });
  };
}
