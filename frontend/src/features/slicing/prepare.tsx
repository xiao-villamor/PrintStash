import { useRef, useState, type ReactNode } from "react";
import {
  Copy,
  Crosshair,
  FileBox,
  FilePlus2,
  Grid2X2,
  BoxSelect,
  Orbit,
  Paintbrush,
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
import type { Tool, View } from "./plate";
import { uiText } from "@/lib/locale";
import type { PartTools } from "./use-part-tools";
import { ViewCube } from "./view-cube";
import { ObjectMenu, type ObjectActions } from "./object-menu";
import { useObjectMenu, type ObjectMenuState } from "./use-object-menu";
import { usePlate } from "./use-plate";
import { useShortcuts } from "./use-shortcuts";
import type { SliceText } from "./text";

interface Props {
  text: SliceText;
  bed: PrintableBed;
  layout: Plate;
  plateNumber: number;
  disabled: boolean;
  undo: boolean;
  redo: boolean;
  issue: string | null;
  edit: (action: EditPlate) => void;
  add: (file: File) => void;
  transfer: ReactNode;
  imported?: boolean;
  parts: PartTools;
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

function AddSource({ text, add, full }: Pick<Props, "text" | "add"> & { full: boolean }) {
  const input = useRef<HTMLInputElement>(null);
  return (
    <>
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
    </>
  );
}

function PlateToolbar({
  text,
  edit,
  undo,
  redo,
  disabled,
  add,
  tool,
  toggle,
  actions,
  arrange,
  parts,
  imported,
}: Pick<Props, "text" | "edit" | "undo" | "redo" | "disabled" | "add" | "parts" | "imported"> & {
  tool: Tool | null;
  toggle: (tool: Tool | null) => void;
  actions: ObjectActions;
  arrange: () => void;
}) {
  const { full, duplicate, orient, center, partTools, resetObject, remove } = actions;
  return (
    <fieldset
      disabled={disabled}
      className="flex min-w-0 flex-wrap items-center gap-1 border-b bg-card px-3 py-2 [&_svg]:size-4"
    >
      {!imported && <AddSource text={text} full={full} add={add} />}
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
      {partTools && (
        <Button
          variant="ghost"
          size="sm"
          aria-pressed={!!parts.tab}
          title={text("partTools")}
          className={cn(parts.tab && "bg-accent text-accent-foreground")}
          onClick={() => (parts.tab ? parts.setTab(null) : partTools())}
        >
          <Paintbrush />
          {text("partTools")}
        </Button>
      )}
      <span className="mx-1 h-5 border-s" />
      <Button variant="ghost" size="sm" onClick={center}>
        <Crosshair />
        {text("center")}
      </Button>
      <Button
        variant="ghost"
        size="sm"
        aria-label={text("resetObject")}
        title={text("resetObject")}
        onClick={resetObject}
      >
        <RotateCcw />
      </Button>
      <Button
        variant="ghost"
        size="sm"
        aria-label={text("remove")}
        title={text("remove") + " (Del)"}
        disabled={!actions.canRemove}
        onClick={remove}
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
  parts,
  menu,
}: Pick<Props, "layout" | "text" | "disabled" | "edit" | "transfer" | "parts"> & {
  menu: ObjectMenuState;
}) {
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
            {...menu.trigger(index, true)}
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
            {parts.slots.length > 1 && (
              <span
                className="size-3 shrink-0 rounded-sm border border-outline"
                aria-hidden
                style={{ backgroundColor: parts.slots[(pose.filament ?? 1) - 1]?.color }}
              />
            )}
            <span className="me-auto truncate">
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

function Movement({
  text,
  parts,
  movement,
  pose,
}: Pick<Props, "text" | "parts"> & { movement: Pose; pose: Pose }) {
  let contents: string;
  const box = movement.modifiers?.[parts.index];
  if (parts.surface.modifier && box) {
    const [x, y, z] =
      parts.mode === "scale" ? [box.width, box.depth, box.height] : [box.x, box.y, box.z];
    contents = text("dimensions", { x: formatNumber(x), y: formatNumber(y), z: formatNumber(z) });
  } else {
    if (
      movement.scale !== pose.scale ||
      movement.rx !== pose.rx ||
      movement.ry !== pose.ry ||
      movement.rz !== pose.rz
    )
      return null;
    contents = text("movement", { x: formatNumber(movement.x), y: formatNumber(movement.y) });
  }
  return (
    <output className="pointer-events-none absolute bottom-4 left-1/2 -translate-x-1/2 rounded-lg border bg-card px-3 py-2 font-mono text-xs">
      {contents}
    </output>
  );
}

function PlateFooter({
  text,
  current,
  view,
  unavailable,
}: {
  text: SliceText;
  current: Piece;
  view: (name: View) => void;
  unavailable: boolean;
}) {
  return (
    <div className="flex flex-wrap items-center gap-1 border-t bg-card px-3 py-2">
      <div className="me-auto flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 px-1">
        <FileBox className="size-4 shrink-0 text-muted-foreground" aria-hidden />
        <span className="max-w-72 truncate font-medium" title={current.source.name}>
          {current.source.name}
        </span>
        <span className="font-mono text-xs text-muted-foreground">{sizeLabel(current, text)}</span>
        <span className="font-mono text-xs text-muted-foreground">
          {formatNumber(current.pose.scale)}%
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
  );
}

function usePlateEditor({ layout, plateNumber, bed, edit, disabled, parts }: Props) {
  const menu = useObjectMenu(
    layout,
    edit,
    disabled || parts.tab === "partPaint" || parts.tab === "partModifiers",
  );
  const [activeTool, setTool] = useState<Tool | null>(null);
  const tool = parts.surface.brush || parts.surface.modifier ? null : activeTool;
  const { items, selected } = layout;
  const current = items[selected];
  const { pose } = current;
  const stage = usePlate(
    bed,
    plateNumber,
    layout,
    tool,
    disabled,
    (action) => {
      if (action.kind === "pose" && tool === "face") setTool(null);
      edit(action);
    },
    parts.surface,
    menu.show,
  );
  const duplicate = () => edit({ kind: "duplicate", bed });
  const arrange = () => edit({ kind: "arrange", bed });
  const orient = () => {
    setTool(null);
    edit({ kind: "orient", bed });
  };
  const toggle = (next: Tool | null) => {
    if (next && parts.tab) parts.setTab(null);
    setTool(tool === next ? null : next);
  };
  const move = (pose: Pose) => {
    setTool(null);
    edit({ kind: "pose", pose });
  };
  const actions: ObjectActions = {
    duplicate,
    orient,
    center: () => move({ ...pose, x: 0, y: 0 }),
    resetObject: () => move(origin),
    face: () => {
      if (tool !== "face") toggle("face");
    },
    partTools: parts.tabs.length
      ? () => {
          toggle(null);
          parts.setTab(parts.tabs[0]);
        }
      : undefined,
    remove: () => edit({ kind: "remove" }),
    full: items.length >= maxObjects,
    canRemove: canRemove(layout),
  };
  useShortcuts(!disabled && !menu.open, {
    pose,
    tool,
    toggle,
    view: stage.view,
    edit,
    duplicate,
    arrange,
    orient,
    parts,
  });
  return { ...stage, menu, current, tool, toggle, actions, arrange };
}

export function Prepare(props: Props) {
  const { text, layout, disabled, issue, edit, transfer, parts } = props;
  const { items, selected } = layout;
  const {
    element,
    cube,
    view,
    unavailable,
    movement,
    menu,
    current,
    tool,
    toggle,
    actions,
    arrange,
  } = usePlateEditor(props);
  const { pose } = current;
  return (
    <>
      <PlateToolbar {...props} {...{ tool, toggle, actions, arrange }} />
      <div className="relative min-h-0 flex-1 overflow-hidden">
        <div
          ref={element}
          {...menu.trigger(selected)}
          tabIndex={menu.blocked ? undefined : 0}
          className="absolute inset-0 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring"
          aria-label={text("buildPlate")}
          aria-description={
            parts.surface.brush
              ? text("paintHint")
              : menu.blocked
                ? text("dragHint")
                : text("dragHint") + " " + text("objectMenuHint")
          }
          role="img"
        />
        <ObjectMenu menu={menu} plate={element} text={text} actions={actions} />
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
          {items.length > 1 && (
            <ObjectList {...{ layout, text, disabled, edit, transfer, parts, menu }} />
          )}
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
        {movement && <Movement text={text} parts={parts} movement={movement} pose={pose} />}
        {issue && !movement && (
          <div
            role="alert"
            className="absolute start-4 bottom-4 end-4 flex w-fit max-w-full items-center gap-3 rounded-lg border bg-card px-3 py-2"
          >
            <span className="text-destructive">{issue}</span>
            {parts.paintRejected ? (
              <Button
                size="sm"
                variant="outline"
                disabled={disabled}
                onClick={() => edit({ kind: "select", index: selected })}
              >
                {uiText("Close")}
              </Button>
            ) : (
              <Button size="sm" variant="outline" disabled={disabled} onClick={arrange}>
                {text("arrange")}
              </Button>
            )}
          </div>
        )}
      </div>
      <PlateFooter text={text} current={current} view={view} unavailable={unavailable} />
    </>
  );
}
