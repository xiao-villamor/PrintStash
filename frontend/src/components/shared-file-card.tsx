import type { ReactNode } from "react";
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
  children,
}: {
  name: string;
  type: string;
  sizeBytes: number;
  triangles: number | null;
  downloadUrl: string | null;
  children?: ReactNode;
}) {
  return (
    <div className="rounded-lg border border-outline-variant bg-surface-container-lowest p-3">
      <div className="flex items-center justify-between gap-2">
        <span className="min-w-0 text-field">{name}</span>
        <span className="text-xs font-medium text-on-surface-variant shrink-0">
          {type.toUpperCase()}
        </span>
      </div>
      {children}
      <div className="mt-1 flex flex-wrap items-center justify-between gap-2">
        <span className="font-mono text-xs text-on-surface-variant">
          {formatBytes(sizeBytes)}
          {triangles
            ? uiText(" · {value1} tris", {
                value1: String(triangles.toLocaleString(currentLocale())),
              })
            : ""}
        </span>
        {downloadUrl !== null && (
          <a
            href={getAssetUrl(downloadUrl)}
            className="inline-flex min-h-11 shrink-0 items-center gap-1.5 text-field font-medium text-primary hover:underline"
          >
            <Download className="size-4" aria-hidden />
            {uiText(" Download")}
          </a>
        )}
      </div>
    </div>
  );
}
