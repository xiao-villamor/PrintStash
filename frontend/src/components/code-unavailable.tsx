import { Button } from "@/components/ui/button";
import { uiText } from "@/lib/locale";

/** Stands in for a part of the page whose code could not be downloaded. */
export function CodeUnavailable() {
  return (
    <div
      role="alert"
      className="flex h-full flex-1 flex-col items-center justify-center gap-3 p-6 text-center text-sm text-muted-foreground"
    >
      <p>{uiText("Something went wrong in this browser tab. Reload the page and try again.")}</p>
      <Button variant="outline" size="sm" onClick={() => window.location.reload()}>
        {uiText("Reload page")}
      </Button>
    </div>
  );
}
