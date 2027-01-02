import { ChevronDown, MoreHorizontal, type LucideIcon } from "lucide-react";
import { useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { DropdownMenu } from "@/components/ui/dropdown-menu";

type InventoryAction = {
  icon: LucideIcon;
  label: string;
  onSelect: () => void;
  separate?: boolean;
};

export function InventoryMenu({
  label,
  items,
  disabled,
  compact = false,
}: {
  label: string;
  items: InventoryAction[];
  disabled: boolean;
  compact?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  return (
    <DropdownMenu
      open={open}
      onOpenChange={setOpen}
      returnFocusRef={trigger}
      role="menu"
      aria-label={label}
      portal
      align="end"
      contentClassName="min-w-52 rounded-lg border bg-popover p-1 text-popover-foreground shadow-lg"
      trigger={
        <Button
          type="button"
          ref={trigger}
          data-menu-trigger
          variant={compact ? "ghost" : "outline"}
          size={compact ? "icon-sm" : "sm"}
          aria-label={label}
          aria-haspopup="menu"
          aria-expanded={open}
          disabled={disabled}
          onClick={() => setOpen(!open)}
        >
          {compact ? (
            <MoreHorizontal aria-hidden className="size-4" />
          ) : (
            <>
              {label}
              <ChevronDown aria-hidden className="size-4" />
            </>
          )}
        </Button>
      }
    >
      {items.map(({ label: name, icon: Icon, onSelect, separate }) => (
        <div key={name} role="none">
          {separate && <div role="separator" className="my-1 border-t" />}
          <button
            type="button"
            role="menuitem"
            className="flex min-h-9 w-full items-center gap-2.5 rounded-md px-2.5 py-2 text-start text-sm hover:bg-popover-hover focus-visible:bg-popover-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            onClick={() => {
              trigger.current?.focus();
              setOpen(false);
              onSelect();
            }}
          >
            <Icon aria-hidden className="size-4 shrink-0 text-muted-foreground" />
            {name}
          </button>
        </div>
      ))}
    </DropdownMenu>
  );
}
