import { ChevronDown, FilePlus2, Paperclip } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { uiText } from "@/lib/locale";

export function AddAttachmentMenu({
  busy,
  onAttach,
  onWrite,
}: {
  busy: boolean;
  onAttach: () => void;
  onWrite: () => void;
}) {
  const [open, setOpen] = useState(false);
  const items = [
    { label: uiText("Attach file"), icon: Paperclip, run: onAttach },
    { label: uiText("New document"), icon: FilePlus2, run: onWrite },
  ];
  return (
    <DropdownMenu
      open={open}
      onOpenChange={setOpen}
      aria-label={uiText("Add attachment")}
      portal
      trigger={
        <Button
          size="xs"
          className="pointer-coarse:h-11"
          disabled={busy}
          loading={busy}
          data-menu-trigger
          aria-haspopup="menu"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
        >
          <Paperclip className="size-3.5" aria-hidden />
          {uiText("Add attachment")}
          <ChevronDown className="size-3.5" aria-hidden />
        </Button>
      }
      contentClassName="min-w-44 border border-border-strong bg-popover p-1 text-popover-foreground shadow-lg"
    >
      {items.map(({ label, icon: Icon, run }) => (
        <Button
          key={label}
          type="button"
          role="menuitem"
          variant="ghost"
          size="sm"
          className="w-full justify-start pointer-coarse:h-11"
          onClick={() => {
            setOpen(false);
            run();
          }}
        >
          <Icon className="size-4" aria-hidden />
          {label}
        </Button>
      ))}
    </DropdownMenu>
  );
}
