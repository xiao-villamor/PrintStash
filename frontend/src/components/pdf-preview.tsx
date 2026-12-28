import { Loader2 } from "lucide-react";

import { CodeUnavailable } from "@/components/code-unavailable";
import { pdfViewer } from "@/components/pdf-viewer-loader";
import { useOnDemand } from "@/lib/lazy-component";

/** The PDF viewer in place, shown in the same frame when its code is already here. */
export function PdfPreview({ file }: { file: Blob }) {
  const code = useOnDemand(pdfViewer);
  if (code.status === "ready") return <code.module.PdfViewer file={file} />;
  if (code.status === "failed") return <CodeUnavailable />;
  return (
    <div
      aria-busy="true"
      className="library-loading-placeholder flex flex-1 items-center justify-center text-muted-foreground"
    >
      <Loader2 className="size-5 animate-spin" aria-hidden />
    </div>
  );
}
