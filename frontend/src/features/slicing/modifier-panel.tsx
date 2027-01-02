import { useState } from "react";
import { Plus, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { inputClasses } from "@/components/ui/input";
import { Segmented } from "@/components/ui/segmented";
import { cn } from "@/lib/utils";
import type { SliceModifier, SliceProfile, SliceSettings } from "@/types/slicing";
import { NumericField } from "./transform-fields";
import { PartControls } from "./part-controls";
import { maxModifiers } from "./part-options";
import type { Piece } from "./placement";
import type { SliceText } from "./text";
import type { PartTools } from "./use-part-tools";

interface Props {
  tools: PartTools;
  text: SliceText;
  profile: SliceProfile;
  settings: SliceSettings;
  change: (modifiers: SliceModifier[]) => void;
}

const kinds = ["modifier", "negative", "support_enforcer", "support_blocker"] as const;
const selectClass = cn(inputClasses, "h-8 min-w-0 truncate px-2 py-1");

function newBox(piece: Piece, kind: SliceModifier["kind"], settings: SliceSettings): SliceModifier {
  const half = (n: number) => Math.max(0.01, Number((n / 2).toFixed(3)));
  const density = piece.pose.overrides?.sparse_infill_density ?? settings.sparse_infill_density;
  return {
    kind,
    x: 0,
    y: 0,
    z: half(piece.height),
    width: half(piece.width),
    depth: half(piece.depth),
    height: half(piece.height),
    ...(kind === "modifier" && { overrides: { sparse_infill_density: density === 40 ? 20 : 40 } }),
  };
}

function BoxFields({
  text,
  box,
  update,
}: Pick<Props, "text"> & {
  box: SliceModifier;
  update: (changes: Partial<SliceModifier>) => void;
}) {
  return (
    <div className="space-y-3">
      {(["volumePosition", "volumeSize"] as const).map((row) => (
        <fieldset key={row} className="flex min-w-0 flex-wrap justify-between gap-2">
          <legend className="mb-1.5 text-muted-foreground">{text(row)}</legend>
          {(["x", "y", "z"] as const).map((dimension, i) => {
            const axis = dimension.toUpperCase();
            const size = row === "volumeSize";
            const key = size ? (["width", "depth", "height"] as const)[i] : dimension;
            return (
              <NumericField
                key={dimension}
                label={text(size ? "dimensionAxis" : "volumeAxis", { axis })}
                caption={axis}
                min={size ? 0.01 : dimension === "z" ? 0 : -1000}
                max={size ? 2000 : 1000}
                value={box[key]}
                commit={(value) => {
                  if (!Number.isFinite(value) || value === box[key] || (size && value <= 0)) return;
                  update({ [key]: value });
                }}
              />
            );
          })}
        </fieldset>
      ))}
      <p className="text-xs text-muted-foreground">{text("volumeHint")}</p>
    </div>
  );
}

export function ModifierPanel({ tools, text, change, settings, profile }: Props) {
  const [kind, setKind] = useState<SliceModifier["kind"]>("modifier");
  const { piece, index, box, setBox, mode, setMode, canModify } = tools;
  const list = piece.pose.modifiers ?? [];
  function update(patch: Partial<SliceModifier>) {
    change(list.map((item, i) => (index === i ? { ...item, ...patch } : item)));
  }
  function add() {
    change([...list, newBox(piece, kind, settings)]);
    setBox(list.length);
    setMode("translate");
  }
  return (
    <div className="space-y-4">
      {canModify && (
        <div className="flex min-w-0 items-center gap-2">
          <select
            className={selectClass}
            value={kind}
            aria-label={text("volumeType")}
            onChange={(e) => {
              const next = kinds.find((item) => item === e.currentTarget.value);
              if (next) setKind(next);
            }}
          >
            {kinds.map((value) => (
              <option key={value} value={value}>
                {text(value)}
              </option>
            ))}
          </select>
          <Button size="sm" variant="outline" onClick={add} disabled={list.length >= maxModifiers}>
            <Plus className="size-4" />
            {text("volumeAdd")}
          </Button>
        </div>
      )}
      {box && (
        <>
          <div className="flex items-center gap-1 border-t pt-3">
            <select
              aria-label={text("volumeSelected")}
              className={selectClass}
              value={index}
              onChange={(event) => setBox(Number(event.currentTarget.value))}
            >
              {list.map((item, i) => (
                <option key={i} value={i}>
                  {i + 1} · {text(item.kind)}
                </option>
              ))}
            </select>
            <Button
              size="icon-sm"
              variant="ghost"
              aria-label={text("volumeRemove")}
              title={text("volumeRemove") + " (Del)"}
              onClick={() => change(list.filter((_, i) => index !== i))}
            >
              <Trash2 className="size-4" />
            </Button>
          </div>
          <fieldset disabled={!canModify} className="min-w-0 space-y-3">
            <Segmented
              label={text("volumeSelected")}
              value={mode}
              onChange={setMode}
              fill
              options={[
                { value: "translate", label: text("translate") },
                { value: "scale", label: text("scale") },
              ]}
            />
            <BoxFields key={index} text={text} box={box} update={update} />
            {box.kind === "modifier" && (
              <div className="border-t pt-3">
                <PartControls
                  text={text}
                  profile={profile}
                  inherited={{ ...settings, ...piece.pose.overrides }}
                  overrides={box.overrides}
                  required
                  change={(overrides) => update({ overrides })}
                />
              </div>
            )}
          </fieldset>
        </>
      )}
    </div>
  );
}
