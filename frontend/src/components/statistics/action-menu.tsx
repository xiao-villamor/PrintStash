import { useRef, useState, type ReactElement } from "react";

import { Button } from "@/components/ui/button";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { cn } from "@/lib/utils";

import "../library-items.css";

export interface MenuAction {
  label: string;
  run: () => void;
  destructive?: boolean;
}

export function ActionMenu({
  label,
  actions,
  trigger,
  align = "end",
}: {
  label: string;
  align?: "start" | "end";
  actions: readonly MenuAction[];
  trigger: Pick<Parameters<typeof Button>[0], "variant" | "size" | "className" | "autoFocus"> & {
    content: ReactElement;
  };
}) {
  const [open, setOpen] = useState(false);
  const opener = useRef<HTMLButtonElement>(null);
  const { content, ...look } = trigger;
  return (
    <DropdownMenu
      open={open}
      onOpenChange={setOpen}
      portal
      align={align}
      returnFocusRef={opener}
      aria-label={label}
      contentClassName="flex w-48 flex-col border border-border bg-popover p-1 text-popover-foreground shadow-lg"
      trigger={
        <Button
          ref={opener}
          data-menu-trigger
          type="button"
          {...look}
          aria-haspopup="menu"
          aria-expanded={open}
          aria-label={label}
          onClick={() => setOpen((shown) => !shown)}
        >
          {content}
        </Button>
      }
    >
      {actions.map(({ label: text, run, destructive }) => (
        <button
          key={text}
          type="button"
          role="menuitem"
          className={cn("library-card-menu-item", destructive && "text-destructive")}
          onClick={() => {
            setOpen(false);
            run();
          }}
        >
          {text}
        </button>
      ))}
    </DropdownMenu>
  );
}
