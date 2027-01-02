import { ChevronDown, ChevronRight } from "lucide-react";
import { useId, useState, type ReactNode } from "react";

/** Keep an editor mounted across toggles so reviewing a receipt preserves its draft. */
export function Disclosure({
  label,
  children,
  open,
  defaultOpen = false,
  onOpenChange,
  className,
  triggerClassName,
}: {
  label: ReactNode;
  children: ReactNode;
  open?: boolean;
  defaultOpen?: boolean;
  onOpenChange?: (expanded: boolean) => void;
  className?: string;
  triggerClassName?: string;
}) {
  const [localOpen, setLocalOpen] = useState(defaultOpen);
  const expanded = open ?? localOpen;
  const id = useId();
  const Icon = expanded ? ChevronDown : ChevronRight;
  return (
    <div className={className} role="group">
      <button
        type="button"
        className={`inline-flex max-w-full items-center gap-1 text-start ${triggerClassName ?? ""}`}
        aria-expanded={expanded}
        aria-controls={id}
        onClick={() => {
          if (open === undefined) setLocalOpen(!expanded);
          onOpenChange?.(!expanded);
        }}
      >
        <Icon className="size-4 shrink-0" aria-hidden />
        <span>{label}</span>
      </button>
      <div id={id} hidden={!expanded}>
        {children}
      </div>
    </div>
  );
}
