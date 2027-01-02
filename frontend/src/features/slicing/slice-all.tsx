import { useId, useState } from "react";
import { ChevronDown, Layers } from "lucide-react";
import { Button } from "@/components/ui/button";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { cn } from "@/lib/utils";
import type { SliceText } from "./text";

interface Props {
  text: SliceText;
  multiple: boolean;
  canRun: boolean;
  submitting: boolean;
  busy: boolean;
  problem: string | null;
  run: () => void;
  all: () => void;
}

export function SliceAll({ text, multiple, canRun, submitting, busy, problem, run, all }: Props) {
  const [menu, setMenu] = useState(false);
  const note = useId();
  const single = (
    <Button
      size="sm"
      title={text("run") + " (Ctrl+R)"}
      disabled={!canRun}
      loading={submitting}
      className={cn(multiple && "rounded-e-none")}
      onClick={run}
    >
      <Layers className="size-4" />
      {text(submitting ? "submit" : "run")}
    </Button>
  );
  if (!multiple) return single;
  return (
    <div className="inline-flex items-center gap-px">
      {single}
      <DropdownMenu
        open={menu}
        onOpenChange={setMenu}
        portal
        aria-label={text("sliceOptions")}
        contentClassName="w-64 border bg-popover p-1 text-popover-foreground"
        trigger={
          <Button
            size="sm"
            className="rounded-s-none px-2"
            disabled={busy || (!canRun && !problem)}
            data-menu-trigger
            aria-label={text("sliceOptions")}
            title={text("sliceOptions")}
            aria-haspopup="menu"
            aria-expanded={menu}
            onClick={() => setMenu(!menu)}
          >
            <ChevronDown className="size-4" />
          </Button>
        }
      >
        <Button
          size="sm"
          variant="ghost"
          className="w-full justify-start"
          role="menuitem"
          disabled={!canRun || !!problem}
          aria-describedby={note}
          onClick={() => {
            setMenu(false);
            all();
          }}
        >
          <Layers className="size-4" />
          {text("runAll")}
        </Button>
        <p id={note} className="px-3 py-1.5 text-xs leading-relaxed text-muted-foreground">
          {problem ?? text("allNote")}
        </p>
      </DropdownMenu>
    </div>
  );
}
