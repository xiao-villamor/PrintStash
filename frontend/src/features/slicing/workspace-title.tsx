import { ArrowLeft, ChevronRight } from "lucide-react";
import { Button } from "@/components/ui/button";
import { uiText } from "@/lib/locale";

export function WorkspaceTitle({ name, back }: { name: string; back: () => void }) {
  return (
    <div className="flex min-w-0 items-center gap-2">
      <Button
        size="icon-sm"
        variant="ghost"
        title={uiText("Back to model")}
        aria-label={uiText("Back to model")}
        onClick={back}
      >
        <ArrowLeft className="size-4" />
      </Button>
      <h1 className="flex min-w-0 items-center gap-2">
        <span className="truncate text-xl font-semibold" title={name}>
          {name}
        </span>
        <ChevronRight className="size-4 shrink-0 text-muted-foreground" aria-hidden />
        <span className="text-sm font-medium text-muted-foreground">
          {uiText("slicing.action")}
        </span>
      </h1>
    </div>
  );
}
