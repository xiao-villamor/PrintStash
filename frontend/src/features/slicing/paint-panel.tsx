import { Eraser } from "lucide-react";
import { Button } from "@/components/ui/button";
import { inputClasses } from "@/components/ui/input";
import { Segmented } from "@/components/ui/segmented";
import { cn } from "@/lib/utils";
import { SlotPicker } from "./filament-palette";
import type { PartTools } from "./use-part-tools";
import type { SliceText } from "./text";
import type { BookEdit } from "./plate-edits";

interface Props {
  tools: PartTools;
  text: SliceText;
  edit: (action: BookEdit) => void;
}

function StrokeMode({ text, tools }: Pick<Props, "text" | "tools">) {
  const { layer, slots, ink, setInk } = tools;
  return (
    <div className="flex flex-wrap items-center gap-1">
      {layer === "colors" ? (
        <SlotPicker text={text} slots={slots} value={ink} onChange={setInk} />
      ) : (
        (["paintEnforce", "paintBlock"] as const).map((key, i) => (
          <Button
            key={key}
            size="sm"
            variant="ghost"
            aria-pressed={ink === i + 1}
            className={cn("gap-1.5", ink === i + 1 && "bg-accent text-accent-foreground")}
            onClick={() => setInk(i + 1)}
          >
            <span
              className={cn("size-3 rounded-sm", i === 0 ? "bg-success" : "bg-destructive")}
              aria-hidden
            />
            {text(key)}
          </Button>
        ))
      )}
      <Button
        size="sm"
        variant="ghost"
        aria-pressed={ink === 0}
        title={text("paintErase") + " (Shift)"}
        className={cn("ms-auto", ink === 0 && "bg-accent text-accent-foreground")}
        onClick={() => setInk(0)}
      >
        <Eraser className="size-4" />
        {text("paintErase")}
      </Button>
    </div>
  );
}

export function PaintPanel({ text, tools, edit }: Props) {
  const { layer, layers, setLayer, diameter, setDiameter, surface, piece, slots } = tools;
  const count = piece.pose[layer]?.reduce((sum, { first, last }) => sum + last - first + 1, 0) ?? 0;
  const configure = layer === "colors" && tools.canColor && slots.length < 2;
  return (
    <div className="space-y-4">
      {layers.length > 1 && (
        <Segmented
          label={text("partPaint")}
          fill
          value={layer}
          onChange={setLayer}
          options={layers.map((value) => ({
            value,
            label: text(value === "supports" ? "support" : "paintColor"),
          }))}
        />
      )}
      {configure && (
        <div className="space-y-2">
          <p className="text-muted-foreground">{text("paintNeedsSlot")}</p>
          <Button size="sm" variant="outline" onClick={() => tools.setTab("partFilaments")}>
            {text("partFilaments")}
          </Button>
        </div>
      )}
      {surface.brush && (
        <>
          <StrokeMode tools={tools} text={text} />
          <label className="grid min-h-8 grid-cols-[8.5rem_minmax(0,1fr)] items-center gap-3">
            <span className="text-muted-foreground">{text("paintDiameter")}</span>
            <select
              className={cn(inputClasses, "h-8 px-2 py-1")}
              aria-label={text("paintDiameter")}
              value={diameter}
              onChange={(e) => setDiameter(Number(e.currentTarget.value))}
            >
              {[0, 1, 2, 4, 8, 12, 20].map((value) => (
                <option key={value} value={value}>
                  {value ? text("millimeters", { value }) : text("paintTriangle")}
                </option>
              ))}
            </select>
          </label>
          <p className="text-xs text-muted-foreground">{text("paintHint")}</p>
        </>
      )}
      <div className="flex flex-wrap items-center justify-between gap-2 border-t pt-2">
        <output className="text-muted-foreground tabular-nums">
          {text("paintCount", { count })}
        </output>
        <Button
          size="sm"
          variant="ghost"
          disabled={!count}
          onClick={() =>
            edit({
              kind: "object",
              changes: layer === "colors" ? { colors: [] } : { supports: [] },
            })
          }
        >
          {text("paintClear")}
        </Button>
      </div>
    </div>
  );
}
