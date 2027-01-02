import type { CSSProperties } from "react";
import { Button } from "@/components/ui/button";
import { Segmented } from "@/components/ui/segmented";
import { formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";
import { TOOLPATH_FEATURE_COLOURS, type ToolpathFeature } from "@/lib/gcode-features";

const FEATURE_LABELS = {
  outer_wall: "Outer wall",
  inner_wall: "Inner wall",
  overhang_wall: "Overhang wall",
  top_bottom: "Top and bottom",
  solid_infill: "Solid infill",
  sparse_infill: "Sparse infill",
  bridge: "Bridge",
  support: "Support",
  skirt_brim: "Skirt and brim",
  other: "Other",
} as const satisfies Record<ToolpathFeature, string>;

function featureSwatch(feature: ToolpathFeature): CSSProperties & { "--toolpath-feature": string } {
  return { "--toolpath-feature": TOOLPATH_FEATURE_COLOURS[feature] };
}

export interface LegendFilters {
  byFilament: boolean;
  hiddenFilaments: number;
  hiddenFeatures: ReadonlySet<ToolpathFeature>;
}

interface Props {
  features: ToolpathFeature[];
  colors: readonly string[] | null;
  used: number;
  filters: LegendFilters;
  change: (filters: LegendFilters) => void;
}

export function ToolpathLegend({ features, colors, used, filters, change }: Props) {
  if (!features.length && !colors) return null;
  const { hiddenFeatures, hiddenFilaments } = filters;
  const byFilament = Boolean(colors) && filters.byFilament;
  const hasHidden = byFilament ? Boolean(hiddenFilaments) : hiddenFeatures.size > 0;
  const secondary = uiText(features.length ? "Features" : "Layers");
  const heading = byFilament ? uiText("Filaments") : secondary;
  function showAll() {
    change(
      byFilament ? { ...filters, hiddenFilaments: 0 } : { ...filters, hiddenFeatures: new Set() },
    );
  }
  function toggleFeature(feature: ToolpathFeature) {
    const next = new Set(hiddenFeatures);
    if (next.has(feature)) next.delete(feature);
    else next.add(feature);
    change({ ...filters, hiddenFeatures: next });
  }
  return (
    <section className="toolpath-section" aria-label={heading}>
      <div className="flex items-center justify-between gap-2">
        {colors ? (
          <Segmented<"filaments" | "features">
            label={uiText("Color")}
            value={byFilament ? "filaments" : "features"}
            options={[
              { value: "filaments", label: uiText("Filaments") },
              { value: "features", label: secondary },
            ]}
            onChange={(choice) => change({ ...filters, byFilament: choice === "filaments" })}
          />
        ) : (
          <h3 className="toolpath-section-title">{heading}</h3>
        )}
        {hasHidden && (
          <Button variant="link" size="sm" className="h-auto p-0 text-xs" onClick={showAll}>
            {uiText("Show all")}
          </Button>
        )}
      </div>
      {byFilament && colors ? (
        <ul className="toolpath-feature-list">
          {colors.map((color, index) => {
            const bit = 1 << index;
            if (!(used & bit)) return null;
            const shown = !(hiddenFilaments & bit);
            const label = uiText("Filament") + " " + formatNumber(index + 1);
            return (
              <li key={index}>
                <button
                  type="button"
                  className="toolpath-feature"
                  aria-label={label}
                  aria-pressed={shown}
                  onClick={() => change({ ...filters, hiddenFilaments: hiddenFilaments ^ bit })}
                >
                  <span
                    aria-hidden
                    className="size-3 shrink-0 rounded-full border border-outline-variant"
                    style={shown ? { backgroundColor: color } : { borderColor: color }}
                  />
                  <span>{label}</span>
                  <span aria-hidden className="ms-auto font-mono text-xs text-muted-foreground">
                    {color}
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      ) : (
        features.length > 0 && (
          <ul className="toolpath-feature-list">
            {features.map((feature) => (
              <li key={feature}>
                <button
                  type="button"
                  aria-pressed={!hiddenFeatures.has(feature)}
                  className="toolpath-feature"
                  onClick={() => toggleFeature(feature)}
                >
                  <span
                    aria-hidden
                    className="toolpath-feature-swatch"
                    style={featureSwatch(feature)}
                  />
                  <span>{uiText(FEATURE_LABELS[feature])}</span>
                </button>
              </li>
            ))}
          </ul>
        )
      )}
    </section>
  );
}
