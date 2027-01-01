import { useState } from "react";
import { Link2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { uiText } from "@/lib/locale";
import type { Pose } from "@/types/slicing";
import type { Piece } from "./placement";
import type { Tool } from "./plate";
import type { SliceText } from "./text";

interface FieldProps {
  label: string;
  caption: string;
  value: number;
  min: number;
  max: number;
  commit: (value: number) => void;
}

export function NumericField({ label, caption, value, min, max, commit }: FieldProps) {
  const [draft, setDraft] = useState<string | null>(null);
  return (
    <label className="flex items-center gap-1.5">
      {caption}
      <Input
        type="number"
        step="any"
        min={min}
        max={max}
        required
        aria-label={label}
        className="h-8 w-22 px-2 py-1 tabular-nums"
        value={draft ?? String(Number(value.toFixed(3)))}
        onFocus={(event) => event.target.select()}
        onChange={(event) => setDraft(event.currentTarget.value)}
        onBlur={(event) => {
          if (draft !== null) commit(event.currentTarget.valueAsNumber);
          setDraft(null);
        }}
        onKeyDown={(event) => {
          if (event.key === "Enter") event.currentTarget.blur();
          if (event.key === "Escape") setDraft(null);
        }}
      />
    </label>
  );
}

interface Props {
  tool: Tool;
  piece: Piece;
  pose: Pose;
  text: SliceText;
  onChange: (pose: Pose) => void;
}

const dimensions = [
  ["X", "width"],
  ["Y", "depth"],
  ["Z", "height"],
] as const;

export function TransformFields({ tool, piece, pose, text, onChange }: Props) {
  if (tool === "face") return <span className="px-1">{text("chooseFace")}</span>;
  if (tool === "scale")
    return (
      <>
        <NumericField
          label={text("scale")}
          caption="%"
          value={pose.scale}
          min={0.01}
          max={10000}
          commit={(scale) => onChange({ ...pose, scale })}
        />
        <span className="text-muted-foreground" title={text("linkedSize")}>
          <Link2 aria-hidden className="size-4" />
          <span className="sr-only">{text("linkedSize")}</span>
        </span>
        {dimensions.map(([axis, dimension]) => {
          const perPercent = piece[dimension] / piece.pose.scale;
          return (
            <NumericField
              key={axis}
              caption={axis}
              label={text("dimensionAxis", { axis })}
              value={perPercent * pose.scale}
              min={perPercent * 0.01}
              max={perPercent * 10000}
              commit={(value) =>
                onChange({ ...pose, scale: Number((value / perPercent).toFixed(9)) })
              }
            />
          );
        })}
        <span className="pe-1 text-muted-foreground">{uiText("mm")}</span>
      </>
    );
  if (tool === "translate")
    return (
      <>
        {(["x", "y"] as const).map((key) => (
          <NumericField
            key={key}
            caption={key.toUpperCase()}
            label={text(key)}
            value={pose[key]}
            min={-1000}
            max={1000}
            commit={(value) => onChange({ ...pose, [key]: value })}
          />
        ))}
        <span className="pe-1 text-muted-foreground">{uiText("mm")}</span>
      </>
    );
  return (
    <>
      {(["rx", "ry", "rz"] as const).map((key) => {
        const axis = key[1].toUpperCase();
        const label = text("quarterTurn", { axis });
        return (
          <div className="flex items-center gap-1" key={key}>
            <NumericField
              label={text(key)}
              caption={axis + "°"}
              min={-36000}
              max={36000}
              value={pose[key]}
              commit={(value) => onChange({ ...pose, [key]: value })}
            />
            <Button
              size="sm"
              variant="ghost"
              title={label}
              aria-label={label}
              onClick={() => onChange({ ...pose, [key]: (pose[key] + 90) % 360 })}
            >
              +90°
            </Button>
          </div>
        );
      })}
    </>
  );
}
