import { useRef, useState, type ReactNode } from "react";
import {
  Copy,
  Crosshair,
  FileBox,
  FilePlus2,
  Grid2X2,
  BoxSelect,
  Orbit,
  Move,
  Redo2,
  Rotate3D,
  RotateCcw,
  Scaling,
  Scan,
  Trash2,
  Undo2,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { TransformFields } from "./transform-fields";
import { formatNumber } from "@/lib/format";
import { cn } from "@/lib/utils";
import type { Pose } from "@/types/slicing";
import { maxObjects, origin, type Piece, type PrintableBed } from "./placement";
import { canRemove, type EditPlate, type Plate } from "./plate-state";
import type { Tool } from "./plate";
import { ViewCube } from "./view-cube";
import { usePlate } from "./use-plate";
import { useShortcuts } from "./use-shortcuts";
import type { SliceText } from "./text";

interface Props {
  text: SliceText;
  bed: PrintableBed;
  layout: Plate;
  disabled: boolean;
  undo: boolean;
  redo: boolean;
  issue: string | null;
  edit: (action: EditPlate) => void;
  add: (file: File) => void;
  transfer: ReactNode;
}

const tools = [
  ["translate", Move, "M"],
  ["rotate", Rotate3D, "R"],
  ["scale", Scaling, "S"],
  ["face", BoxSelect, "F"],
] as const;
function sizeLabel(piece: Piece, text: SliceText) {
  const mm = (value: number) =>
    formatNumber(value, { minimumFractionDigits: 1, maximumFractionDigits: 1 });
  return text("dimensions", { x: mm(piece.width), y: mm(piece.depth), z: mm(piece.height) });
}

function PlateToolbar({
  text,
  layout,
  edit,
  undo,
  redo,
  disabled,
  add,
  tool,
  toggle,
  duplicate,
  arrange,
  orient,
  move,
}: Pick<Props, "text" | "layout" | "edit" | "undo" | "redo" | "disabled" | "add"> & {
  tool: Tool | null;
  toggle: (tool: Tool | null) => void;
  duplicate: () => void;
  arrange: () => void;
  orient: () => void;
  move: (pose: Pose) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  const full = layout.items.length >= maxObjects;
  const { pose } = layout.items[layout.selected];
  return (
    <fieldset
      disabled={disabled}
      className="flex min-w-0 flex-wrap items-center gap-1 border-b bg-card px-3 py-2 [&_svg]:size-4"
    >
      <Button variant="ghost" size="sm" disabled={full} onClick={() => input.current?.click()}>
        <FilePlus2 />
        {text("add")}
      </Button>
      <input
        ref={input}
        hidden
        type="file"
        accept=".stl"
        aria-label={text("add")}
        onChange={(event) => {
          const file = event.target.files?.[0];
          event.target.value = "";
          if (file) add(file);
        }}
      />
      <Button
        variant="ghost"
        size="sm"
        title={text("duplicate") + " (Ctrl+K)"}
        disabled={full}
        onClick={duplicate}
      >
        <Copy />
        {text("duplicate")}
      </Button>
      <Button variant="ghost" size="sm" title={text("arrange") + " (A)"} onClick={arrange}>
        <Grid2X2 />
        {text("arrange")}
      </Button>
      <Button variant="ghost" size="sm" title={text("orient") + " (Shift+A)"} onClick={orient}>
        <Orbit />
        {text("orient")}
      </Button>
      <span className="mx-1 h-5 border-s" />
      {tools.map(([name, Icon, key]) => (
        <Button
          variant="ghost"
          size="sm"
          key={name}
          aria-pressed={tool === name}
          className={cn(tool === name && "bg-accent text-accent-foreground")}
          title={text(name) + " (" + key + ")"}
          onClick={() => toggle(name)}
        >
          <Icon />
          {text(name)}
        </Button>
      ))}
      <span className="mx-1 h-5 border-s" />
      <Button variant="ghost" size="sm" onClick={() => move({ ...pose, x: 0, y: 0 })}>
        <Crosshair />
        {text("center")}
      </Button>
      <Button
        variant="ghost"
        size="sm"
        aria-label={text("resetObject")}
        title={text("resetObject")}
        onClick={() => move(origin)}
      >
        <RotateCcw />
      </Button>
      <Button
        variant="ghost"
        size="sm"
        aria-label={text("remove")}
        title={text("remove") + " (Del)"}
        disabled={!canRemove(layout)}
        onClick={() => edit({ kind: "remove" })}
      >
        <Trash2 />
      </Button>
      <Button
        variant="ghost"
        size="sm"
        className="ms-auto"
        aria-label={text("undo")}
        title={text("undo") + " (Ctrl+Z)"}
        disabled={!undo}
        onClick={() => edit({ kind: "undo" })}
      >
        <Undo2 />
      </Button>
      <Button
        variant="ghost"
        size="sm"
        aria-label={text("redo")}
        title={text("redo") + " (Ctrl+Y)"}
        disabled={!redo}
        onClick={() => edit({ kind: "redo" })}
      >
        <Redo2 />
      </Button>
    </fieldset>
  );
}

function ObjectList({
  layout,
  text,
  disabled,
  edit,
  transfer,
}: Pick<Props, "layout" | "text" | "disabled" | "edit" | "transfer">) {
  const { items, selected } = layout;
  const listLabel = text("objects");
  return (
    <div className="pointer-events-auto w-56 max-w-full overflow-hidden rounded-lg border bg-card">
      <div className="flex items-center border-b px-3 py-2 font-medium">
        {listLabel}
        <span className="ms-auto text-muted-foreground">{items.length}</span>
      </div>
      <div className="max-h-[250px] overflow-auto p-1" role="group" aria-label={listLabel}>
        {items.map(({ source, pose }, index) => (
          <Button
            key={index}
            variant="ghost"
            size="sm"
            disabled={disabled}
            aria-pressed={index === selected}
            title={source.name}
            className={cn(
              "flex w-full justify-between gap-2 px-2 text-sm",
              index === selected && "bg-accent text-accent-foreground",
            )}
            onClick={() => edit({ kind: "select", index })}
          >
            <span className="truncate">
              {index + 1} · {source.name}
            </span>
            <span className="text-xs text-muted-foreground">{formatNumber(pose.scale)}%</span>
          </Button>
        ))}
      </div>
      {transfer}
    </div>
  );
}

export function Prepare({
  text,
  bed,
  layout,
  disabled,
  undo,
  redo,
  issue,
  edit,
  add,
  transfer,
}: Props) {
  const [tool, setTool] = useState<Tool | null>(null);
  const { items, selected } = layout;
  const current = items[selected];
  const { pose } = current;
  const { element, cube, view, unavailable, movement } = usePlate(
    bed,
    layout,
    tool,
    disabled,
    (action) => {
      if (action.kind === "pose" && tool === "face") setTool(null);
      edit(action);
    },
  );
  const duplicate = () => edit({ kind: "duplicate", bed });
  const arrange = () => edit({ kind: "arrange", bed });
  const orient = () => {
    setTool(null);
    edit({ kind: "orient", bed });
  };
  const toggle = (next: Tool | null) => setTool(tool === next ? null : next);
  const move = (pose: Pose) => {
    setTool(null);
    edit({ kind: "pose", pose });
  };
  useShortcuts(!disabled, { pose, tool, toggle, view, edit, duplicate, arrange, orient });
  return (
    <>
      <PlateToolbar
        {...{
          text,
          layout,
          edit,
          undo,
          redo,
          disabled,
          add,
          tool,
          toggle,
          duplicate,
          arrange,
          orient,
          move,
        }}
      />
      <div className="relative min-h-0 flex-1 overflow-hidden">
        <div
          ref={element}
          className="absolute inset-0"
          aria-label={text("buildPlate")}
          aria-description={text("dragHint")}
          role="img"
        />
        {!unavailable && (
          <div className="pointer-events-none absolute top-3 end-3">
            <ViewCube ref={cube} text={text} view={view} />
          </div>
        )}
        {unavailable && (
          <div
            className="absolute inset-0 flex items-center justify-center p-8 text-muted-foreground"
            role="status"
          >
            {text("graphics")}
          </div>
        )}
        <div className="pointer-events-none absolute start-3 top-3 end-3 flex flex-wrap items-start gap-3">
          {items.length > 1 && <ObjectList {...{ layout, text, disabled, edit, transfer }} />}
          {tool && (
            <fieldset
              disabled={disabled}
              aria-label={text(tool)}
              className="pointer-events-auto flex min-w-0 flex-wrap items-center gap-3 rounded-lg border bg-card p-2"
            >
              <TransformFields
                key={tool + "-" + selected}
                tool={tool}
                text={text}
                piece={current}
                pose={movement ?? pose}
                onChange={(pose) => edit({ kind: "pose", pose })}
              />
            </fieldset>
          )}
        </div>
        {movement &&
          movement.scale === pose.scale &&
          movement.rx === pose.rx &&
          movement.ry === pose.ry &&
          movement.rz === pose.rz && (
            <output className="pointer-events-none absolute bottom-4 left-1/2 -translate-x-1/2 rounded-lg border bg-card px-3 py-2 font-mono text-xs">
              {text("movement", { x: formatNumber(movement.x), y: formatNumber(movement.y) })}
            </output>
          )}
        {issue && !movement && (
          <div
            role="alert"
            className="absolute start-4 bottom-4 end-4 flex w-fit max-w-full items-center gap-3 rounded-lg border bg-card px-3 py-2"
          >
            <span className="text-destructive">{issue}</span>
            <Button size="sm" variant="outline" disabled={disabled} onClick={arrange}>
              {text("arrange")}
            </Button>
          </div>
        )}
      </div>
      <div className="flex flex-wrap items-center gap-1 border-t bg-card px-3 py-2">
        <div className="me-auto flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 px-1">
          <FileBox className="size-4 shrink-0 text-muted-foreground" aria-hidden />
          <span className="max-w-72 truncate font-medium" title={current.source.name}>
            {current.source.name}
          </span>
          <span className="font-mono text-xs text-muted-foreground">
            {sizeLabel(current, text)}
          </span>
          <span className="font-mono text-xs text-muted-foreground">
            {formatNumber(pose.scale)}%
          </span>
        </div>
        {(["iso", "top", "front", "fit"] as const).map((name) => (
          <Button
            key={name}
            size="sm"
            variant="ghost"
            disabled={unavailable}
            className={cn(name === "fit" && "ms-2")}
            onClick={() => view(name)}
          >
            {name === "fit" && <Scan className="size-4" />}
            {text(name)}
          </Button>
        ))}
      </div>
    </>
  );
}
