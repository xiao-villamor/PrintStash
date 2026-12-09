import { ArrowRight, ChevronDown } from "lucide-react";
import { useId, useState } from "react";

import { Button } from "@/components/ui/button";
import { Chip } from "@/components/ui/chip";
import { uiText } from "@/lib/locale";
import type { PreparePrintRead } from "@/types/printers";
import type { SpoolRead } from "@/types/spoolman";

import { formatSpoolWeight } from "./loaded-spool-weight";
import { filamentHex } from "./shelf-spool-match";
import { buildShelfReview, type ShelfReview } from "./shelf-spool-review";

type Row = ShelfReview["rows"][number];
type Candidate = Row["groups"][number][number];

function Swatch({ color }: { color: string | null }) {
  const hex = filamentHex(color);
  return (
    hex && (
      <span
        role="img"
        aria-label={`#${hex}`}
        title={`#${hex}`}
        className="inline-block size-2.5 shrink-0 rounded-full border border-foreground/25"
        style={{ backgroundColor: `#${hex}` }}
      />
    )
  );
}

function location(spool: SpoolRead) {
  return `#${spool.id} · ${spool.location?.trim() || uiText("Location unknown")}`;
}

function toolLabels(tools: readonly number[]) {
  return tools.map((tool) => `T${tool}`).join(", ");
}

function Alternatives({ row, review }: { row: Row; review: ShelfReview }) {
  const [open, setOpen] = useState(false);
  const optionsId = useId();
  const count = row.groups.reduce((sum, group) => sum + group.length, 0);
  if (count <= (row.recommended ? 1 : 0)) return null;
  const groups = [...row.groups].sort(
    (a, b) =>
      Number(b.some((item) => item === row.recommended)) -
      Number(a.some((item) => item === row.recommended)),
  );
  return (
    <div className="border-t border-border text-xs">
      <Button
        type="button"
        size="xs"
        variant="ghost"
        className="w-full justify-start rounded-none text-muted-foreground focus-visible:ring-inset"
        aria-expanded={open}
        aria-controls={optionsId}
        onClick={() => setOpen((current) => !current)}
      >
        {groups.length === 1 && count > 1
          ? uiText("{value1} of {value2} spools have enough filament", {
              value1: String(
                groups[0].filter(({ balance }) => balance !== null && balance >= 0).length,
              ),
              value2: String(count),
            })
          : uiText("Spool options")}
        <ChevronDown
          aria-hidden="true"
          className={open ? "size-3 shrink-0 rotate-180" : "size-3 shrink-0"}
        />
      </Button>
      <div id={optionsId} hidden={!open} className="divide-y divide-border border-t border-border">
        {groups.map((group) => {
          const { spool } = group[0];
          return (
            <div key={spool.id}>
              <div className="flex items-center gap-1.5 bg-muted/40 px-2.5 py-1.5 font-medium">
                <Swatch color={spool.color_hex} />
                <span className="wrap-anywhere">
                  {[spool.vendor_name, spool.filament_name ?? spool.name]
                    .filter(Boolean)
                    .join(" · ") || spool.material}
                </span>
              </div>
              <ul className="divide-y divide-border">
                {[...group]
                  .sort((a, b) => Number(b === row.recommended) - Number(a === row.recommended))
                  .map((item) => (
                    <Alternative
                      key={item.spool.id}
                      item={item}
                      assigned={
                        item === row.recommended ? undefined : review.assignments.get(item.spool.id)
                      }
                    />
                  ))}
              </ul>
            </div>
          );
        })}
      </div>
    </div>
  );
}

function Alternative({
  item: { spool, balance },
  assigned,
}: {
  item: Candidate;
  assigned?: number[];
}) {
  return (
    <li className="flex flex-wrap justify-between gap-x-2 gap-y-0.5 px-2.5 py-1.5">
      <div className="min-w-0">
        <p className="wrap-anywhere">{location(spool)}</p>
        {balance !== null && (
          <p className="text-muted-foreground">{formatSpoolWeight(spool.remaining_weight!)}</p>
        )}
        {assigned && (
          <p className="text-muted-foreground">
            {uiText("Suggested for {value1}", { value1: toolLabels(assigned) })}
          </p>
        )}
      </div>
      <span
        className={balance !== null && balance < 0 ? "text-destructive" : "text-muted-foreground"}
      >
        {balance === null
          ? uiText("Weight unverified")
          : balance < 0
            ? uiText("Short by {value1}", { value1: formatSpoolWeight(-balance) })
            : uiText("Est. after print {value1}", { value1: formatSpoolWeight(balance) })}
      </span>
    </li>
  );
}

function ShelfSpoolCard({ row, review }: { row: Row; review: ShelfReview }) {
  const first = row.tools[0].requirement;
  const loaded = row.loaded;
  const spool = row.recommended?.spool;
  const shade = row.status === "loaded" ? row.loadedDistance : row.recommended?.distance;
  const actualColor = spool?.color_hex ?? row.loadedColor;
  return (
    <li className="min-w-0 overflow-hidden rounded-lg border border-border bg-card">
      <div className="space-y-1 px-2.5 py-2">
        <div className="flex flex-wrap items-start justify-between gap-x-2 gap-y-1">
          <div className="flex min-w-0 items-center gap-1.5 text-sm font-medium">
            <Swatch color={first.color_hex} />
            <span className="wrap-anywhere">
              {[
                toolLabels(row.tools.map(({ requirement }) => requirement.tool_index)),
                first.material_type,
                row.needed === null ? uiText("Weight unverified") : formatSpoolWeight(row.needed),
              ]
                .filter(Boolean)
                .join(" · ")}
            </span>
          </div>
          {spool ? (
            <span className="min-w-0 text-sm font-medium wrap-anywhere">{location(spool)}</span>
          ) : (
            <Chip
              tone={
                row.status === "loaded"
                  ? "success"
                  : row.status === "missing"
                    ? "destructive"
                    : "neutral"
              }
            >
              {uiText(
                row.status === "loaded"
                  ? "Loaded"
                  : row.status === "missing"
                    ? "Still needed"
                    : "Check spool data",
              )}
            </Chip>
          )}
        </div>
        {loaded && loaded.spool_id !== null && (
          <p className="text-xs text-muted-foreground">
            {[
              loaded.label,
              loaded.spool_name,
              `#${loaded.spool_id}`,
              loaded.remaining_weight_g === null
                ? null
                : formatSpoolWeight(loaded.remaining_weight_g),
            ]
              .filter(Boolean)
              .join(" · ")}
          </p>
        )}
        {spool && (
          <p className="text-xs text-muted-foreground">
            {uiText("On spool {value1}", { value1: formatSpoolWeight(spool.remaining_weight!) })}
            {shade === 0 && ` · ${uiText("Exact color")}`}
          </p>
        )}
        {shade != null && shade > 0 && (
          <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
            <Swatch color={first.color_hex} />
            <ArrowRight aria-hidden="true" className="size-3" />
            <Swatch color={actualColor} />
            {uiText("Close shade")}
          </div>
        )}
        {row.loadedProblem === "material" && (
          <p className="text-xs text-muted-foreground">{uiText("Material mismatch")}</p>
        )}
        {row.loadedProblem === "color" && (
          <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
            <Swatch color={first.color_hex} />
            <ArrowRight aria-hidden="true" className="size-3" />
            <Swatch color={row.loadedColor} />
            {uiText("Loaded color differs")}
          </div>
        )}
        {row.loadedShortBy !== null && row.loadedShortBy > 0 && (
          <p className="text-xs text-muted-foreground">
            {uiText("Loaded spool short by {value1}", {
              value1: formatSpoolWeight(row.loadedShortBy),
            })}
          </p>
        )}
        {row.status === "missing" && (
          <p className="text-xs text-muted-foreground">
            {uiText(
              row.groups.flat().some(({ balance }) => balance !== null && balance >= 0)
                ? "Matching stock spools are suggested for other tools."
                : "No matching stock spool has enough filament.",
            )}
          </p>
        )}
        {row.status === "unverified" && row.needed !== null && !filamentHex(first.color_hex) && (
          <p className="text-xs text-muted-foreground">{uiText("Sliced color unavailable")}</p>
        )}
      </div>
      <Alternatives row={row} review={review} />
    </li>
  );
}

export function ShelfSpoolCards({
  setup,
  stock,
}: {
  setup: PreparePrintRead;
  stock: readonly SpoolRead[] | null;
}) {
  const review = buildShelfReview(setup, stock);
  const { loaded, shelf, missing, unverified } = review.counts;
  return (
    <section aria-label={uiText("Used by this plate")} className="space-y-1.5">
      <h3 className="text-sm font-medium">{uiText("Used by this plate")}</h3>
      <p className="text-xs text-muted-foreground">
        {uiText("{value1} loaded · {value2} from stock · {value3} still needed", {
          value1: String(loaded),
          value2: String(shelf),
          value3: String(missing),
        })}
        {unverified > 0 && ` · ${uiText("{value1} to verify", { value1: String(unverified) })}`}
      </p>
      <ul className="space-y-1.5">
        {review.rows.map((row) => (
          <ShelfSpoolCard key={row.tools[0].requirement.tool_index} row={row} review={review} />
        ))}
      </ul>
    </section>
  );
}
