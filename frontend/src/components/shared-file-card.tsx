import type { ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Download } from "lucide-react";

import { getAssetUrl } from "@/lib/api";
import { formatBytes } from "@/lib/format";
import { currentLocale, uiText } from "@/lib/locale";

/** One file of a shared Model. It offers a download only when the link allows it. */
export function SharedFileCard({
  name,
  type,
  sizeBytes,
  triangles,
  downloadUrl,
  primary,
  children,
}: {
  name: string;
  type: string;
  sizeBytes: number;
  triangles: number | null;
  primary: boolean;
  downloadUrl: string | null;
  children?: ReactNode;
}) {
  return (
    <div className="space-y-3 rounded-lg border border-border bg-card p-4">
      <div className="flex items-start gap-3">
        <span className="shrink-0 rounded-md bg-muted px-2 py-1 text-xs font-medium">
          {type.toUpperCase()}
        </span>
        <div className="min-w-0 space-y-1">
          <p className="text-sm font-medium">{name}</p>
          {children}
          <p className="text-xs tabular-nums text-muted-foreground">
            {formatBytes(sizeBytes)}
            {triangles
              ? uiText(" · {value1} tris", { value1: triangles.toLocaleString(currentLocale()) })
              : ""}
          </p>
        </div>
      </div>
      {downloadUrl !== null && (
        <Button asChild className="w-full" variant={primary ? "default" : "outline"}>
          <a href={getAssetUrl(downloadUrl)}>
            <Download className="size-4" aria-hidden />
            {uiText(" Download")}
          </a>
        </Button>
      )}
    </div>
  );
}
