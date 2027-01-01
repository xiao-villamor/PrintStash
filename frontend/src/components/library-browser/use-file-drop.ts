import { useRef, useState, type DragEvent } from "react";
import type { UploadMode } from "@/components/upload-modal";
import {
  entriesFromDataTransfer,
  isArchiveFile,
  isBulkFile,
  isGcodeFile,
  walkEntries,
  type BulkItem,
} from "@/lib/bulk-upload";
import type { LibraryUpload } from "./use-library-upload";

function classifyDrop(files: File[]): { files: File[]; mode: UploadMode } | null {
  const models = files.filter((file) => isBulkFile(file.name));
  const gcodes = models.filter((file) => isGcodeFile(file.name));
  const sources = models.filter((file) => !isGcodeFile(file.name));
  const zips = files.filter((file) => isArchiveFile(file.name));
  if (sources.length > 1 || gcodes.length > 1) return { mode: "bulk", files: models };
  if (models.length > 0) return { mode: "files", files: [...sources, ...gcodes] };
  if (zips.length > 0) return { mode: "zip", files: [zips[0]] };
  return null;
}

function isFileDrag(event: DragEvent) {
  return event.dataTransfer.types.includes("Files");
}

/**
 * File drops anywhere on the page; one over a folder card uploads into that
 * folder. Only drags carrying "Files" count: a Model moved between folders
 * carries its own type, which the folder targets handle.
 */
export function useFileDrop(canUpload: boolean, startWithDrop: LibraryUpload["startWithDrop"]) {
  const [dragging, setDragging] = useState(false);
  const depth = useRef(0);
  return {
    dragging,
    handlers: {
      onDragEnter(event: DragEvent) {
        if (!isFileDrag(event)) return;
        event.preventDefault();
        if (++depth.current === 1) setDragging(true);
      },
      onDragOver(event: DragEvent) {
        if (!isFileDrag(event)) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = "copy";
      },
      onDragLeave(event: DragEvent) {
        if (!isFileDrag(event)) return;
        event.preventDefault();
        if (--depth.current <= 0) {
          depth.current = 0;
          setDragging(false);
        }
      },
      async onDrop(event: DragEvent) {
        if (!isFileDrag(event)) return;
        event.preventDefault();
        depth.current = 0;
        setDragging(false);
        if (!canUpload) return;
        const collection =
          event.target instanceof Element
            ? (event.target
                .closest("[data-collection-path]")
                ?.getAttribute("data-collection-path") ?? null)
            : null;
        const entries = entriesFromDataTransfer(event.dataTransfer.items);
        let items: BulkItem[] | undefined;
        let files: File[];
        if (entries.length > 0) {
          items = await walkEntries(entries);
          files = items.map((item) => item.file);
        } else {
          files = Array.from(event.dataTransfer.files);
        }
        const dropped = classifyDrop(files);
        if (!dropped) return;
        startWithDrop(
          {
            ...dropped,
            mode: items?.some((item) => item.relPath !== "") ? "bulk" : dropped.mode,
            items,
          },
          collection,
        );
      },
    },
  };
}
