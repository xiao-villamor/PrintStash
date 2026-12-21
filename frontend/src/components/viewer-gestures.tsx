"use client";

import { Check, Rotate3D } from "lucide-react";
import { useState } from "react";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";

const GUARD_CLASS =
  "viewer-gestures absolute inset-0 hidden items-start justify-end p-3 max-[54rem]:flex pointer-coarse:flex [@media(max-height:32rem)]:items-center";

/** Lets a swipe scroll past a canvas whose preview is still loading. */
export function ViewerGestureGuard() {
  return (
    <div data-slot="viewer-gesture-guard" className={cn(GUARD_CLASS, "pointer-events-auto")} />
  );
}

// The guard lets a swipe scroll past the canvas. Only the visible button
// opts into OrbitControls, so tapping the model does not trap the next swipe.
export function ViewerGestures() {
  useUiLocale();
  const [rotating, setRotating] = useState(false);
  const Icon = rotating ? Check : Rotate3D;

  return (
    <div
      data-slot="viewer-gesture-guard"
      className={cn(GUARD_CLASS, rotating ? "pointer-events-none" : "pointer-events-auto")}
    >
      <button
        type="button"
        data-preview-dismiss={rotating || undefined}
        className="pointer-events-auto flex min-h-11 items-center gap-1.5 rounded-md border border-border bg-card px-3 text-xs font-medium text-card-foreground hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring"
        onClick={() => setRotating(!rotating)}
        onKeyDown={(event) => {
          if (rotating && event.key === "Escape") {
            event.stopPropagation();
            setRotating(false);
          }
        }}
      >
        <Icon className="size-4" aria-hidden />
        {rotating ? uiText("Done") : uiText("viewer.rotatePreview")}
      </button>
    </div>
  );
}
