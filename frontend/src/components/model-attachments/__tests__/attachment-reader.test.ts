/** Reaching for an attachment starts the code that will read it, and only that code. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { attachmentReader, warmAttachment } from "@/components/model-attachments/attachment-reader";
import { pdfViewer } from "@/components/pdf-viewer-loader";
import type { DocumentListItem } from "@/types";

const GUIDE: DocumentListItem = {
  id: 3,
  edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  edit_version: 1,
  name: "Assembly guide",
  kind: "markdown",
  collection: null,
  collection_id: null,
  multipart_model_id: null,
  model_id: 42,
  filename: null,
  effective_role: "admin",
  updated_at: "2026-01-01T00:00:00Z",
};

describe("warmAttachment", () => {
  beforeEach(() => {
    vi.spyOn(attachmentReader, "load").mockRejectedValue(new Error("offline"));
    vi.spyOn(pdfViewer, "load").mockRejectedValue(new Error("offline"));
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("starts the PDF code beside the reader for a PDF", () => {
    warmAttachment({ ...GUIDE, kind: "pdf", filename: "manual.pdf" });

    expect(attachmentReader.load).toHaveBeenCalledOnce();
    expect(pdfViewer.load).toHaveBeenCalledOnce();
  });

  it("leaves the PDF code alone for a guide", () => {
    warmAttachment(GUIDE);

    expect(attachmentReader.load).toHaveBeenCalledOnce();
    expect(pdfViewer.load).not.toHaveBeenCalled();
  });
});
