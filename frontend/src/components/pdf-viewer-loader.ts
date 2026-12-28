import { onDemand } from "@/lib/lazy-component";

/** pdf.js is heavy: its code starts when a PDF is about to open, not with the page. */
export const pdfViewer = onDemand(() => import("@/components/pdf-viewer"));
