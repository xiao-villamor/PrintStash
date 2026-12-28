import { pdfViewer } from "@/components/pdf-viewer-loader";
import { attachmentType } from "@/lib/attachment-type";
import { onDemand, warmImport } from "@/lib/lazy-component";
import type { DocumentListItem } from "@/types";

export const attachmentReader = onDemand(() => import("@/pages/document-detail"));

/** Start the code that reads an attachment as soon as someone reaches for it. */
export function warmAttachment(document: DocumentListItem): void {
  warmImport(attachmentReader.load);
  if (attachmentType(document) === "pdf") warmImport(pdfViewer.load);
}
