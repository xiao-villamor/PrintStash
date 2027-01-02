import { Fragment, type RefObject } from "react";
import { BoxSelect, Copy, Crosshair, Orbit, Paintbrush, RotateCcw, Trash2 } from "lucide-react";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { cn } from "@/lib/utils";
import type { ObjectMenuState } from "./use-object-menu";
import type { SliceText } from "./text";

const entries = [
  ["center", Crosshair, null],
  ["face", BoxSelect, "F"],
  ["orient", Orbit, "Shift+A"],
  ["resetObject", RotateCcw, null],
  ["partTools", Paintbrush, null],
  ["duplicate", Copy, "Ctrl+K"],
  ["remove", Trash2, "Del"],
] as const;

export interface ObjectActions {
  center: () => void;
  face: () => void;
  orient: () => void;
  resetObject: () => void;
  partTools?: () => void;
  duplicate: () => void;
  remove: () => void;
  full: boolean;
  canRemove: boolean;
}

export function ObjectMenu({
  menu,
  plate,
  actions,
  text,
}: {
  menu: ObjectMenuState;
  plate: RefObject<HTMLElement | null>;
  actions: ObjectActions;
  text: SliceText;
}) {
  if (!menu.point) return null;
  return (
    <DropdownMenu
      portal
      trigger={null}
      open={menu.open}
      anchorPoint={menu.point}
      returnFocusRef={menu.opener}
      onOpenChange={menu.change}
      aria-label={text("objectMenu", { number: menu.number })}
      contentClassName="w-max min-w-56 border border-outline bg-popover p-1 text-popover-foreground"
    >
      {entries.map(([name, Icon, key]) => {
        const run = actions[name];
        if (!run) return null;
        const remove = name === "remove";
        return (
          <Fragment key={name}>
            {(name === "partTools" || remove) && <hr className="my-1 border-border" />}
            <button
              type="button"
              role="menuitem"
              disabled={remove ? !actions.canRemove : name === "duplicate" && actions.full}
              className={cn(
                "flex w-full items-center gap-2 rounded-md px-3 py-2 text-start text-sm hover:bg-popover-hover focus-visible:bg-popover-hover focus-visible:outline-none disabled:pointer-events-none disabled:opacity-50",
                remove && "text-destructive",
              )}
              onClick={() => {
                menu.change(false);
                const focus = remove ? plate : menu.opener;
                focus.current?.focus({ preventScroll: true });
                run();
              }}
            >
              <Icon aria-hidden className="size-4 shrink-0" />
              {text(name)}
              {key && (
                <kbd aria-hidden className="ms-auto ps-4 font-mono text-xs text-muted-foreground">
                  {key}
                </kbd>
              )}
            </button>
          </Fragment>
        );
      })}
    </DropdownMenu>
  );
}
