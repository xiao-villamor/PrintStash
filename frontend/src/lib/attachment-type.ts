import type { DocumentListItem } from "@/types";

export type AttachmentType = "image" | "video" | "pdf" | "guide" | "file";

type Named = Pick<DocumentListItem, "kind" | "filename">;

const IMAGE = /\.(png|jpe?g|gif|webp)$/i;

function extensionOf(filename: string | null | undefined): string {
  return filename?.match(/\.([^.]+)$/)?.[1]?.toLowerCase() ?? "";
}

/** The type a browser plays the file as, or null when it is no known video. */
export function videoMediaType(filename: string | null | undefined): string | null {
  switch (extensionOf(filename)) {
    case "mp4":
    case "m4v":
      return "video/mp4";
    case "webm":
      return "video/webm";
    case "mov":
      return "video/quicktime";
    case "ogv":
      return "video/ogg";
    default:
      return null;
  }
}

export function attachmentType({ kind, filename }: Named): AttachmentType {
  if (kind === "markdown") return "guide";
  if (kind === "pdf") return "pdf";
  if (filename && IMAGE.test(filename)) return "image";
  return videoMediaType(filename) ? "video" : "file";
}

/** The format a reader knows the file by. */
export function attachmentFormat({ kind, filename }: Named): string {
  return kind === "markdown" ? "Markdown" : extensionOf(filename).toUpperCase() || kind;
}
