import { ChevronLeft, ChevronRight, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { uiText } from "@/lib/locale";

/** Full-size controls let the reader step through adjacent hours or days
 * without hitting a narrow mark. Retain focus at the ends for Escape. */
export function IntervalDetails({
  name,
  index,
  count,
  description,
  onClose,
  onStep,
}: {
  name: string;
  index: number;
  count: number;
  description: string;
  onClose: () => void;
  onStep: (offset: -1 | 1) => void;
}) {
  return (
    <>
      <div className="flex items-center gap-1">
        <strong className="flex-1 px-2 font-medium wrap-anywhere">{name}</strong>
        <Button
          variant="ghost"
          size="icon"
          className="size-11"
          aria-label={uiText("Close")}
          onClick={onClose}
        >
          <X className="size-4" aria-hidden />
        </Button>
      </div>
      <div className="flex items-center gap-1">
        <Button
          variant="outline"
          size="icon"
          className="size-11 shrink-0 aria-disabled:cursor-disabled aria-disabled:opacity-65"
          aria-label={uiText("Previous")}
          aria-disabled={index === 0}
          onClick={() => {
            if (index > 0) onStep(-1);
          }}
        >
          <ChevronLeft className="size-4" aria-hidden />
        </Button>
        <output className="flex-1 text-center text-xs tabular-nums">{description}</output>
        <Button
          variant="outline"
          size="icon"
          className="size-11 shrink-0 aria-disabled:cursor-disabled aria-disabled:opacity-65"
          aria-label={uiText("Next")}
          aria-disabled={index === count - 1}
          onClick={() => {
            if (index < count - 1) onStep(1);
          }}
        >
          <ChevronRight className="size-4" aria-hidden />
        </Button>
      </div>
    </>
  );
}
